package scaler

import (
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"testing"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
)

func TestCores(t *testing.T) {
	tests := []struct {
		name     string
		previous cpuSample
		current  cpuSample
		want     float64
		ok       bool
	}{
		{"one core of four", cpuSample{0, 0, 4}, cpuSample{15e9, 60e9, 4}, 1, true},
		{"half a core", cpuSample{10e9, 100e9, 4}, cpuSample{17.5e9, 160e9, 4}, 0.5, true},
		{"idle", cpuSample{5e9, 100e9, 4}, cpuSample{5e9, 160e9, 4}, 0, true},
		{"a restarted container", cpuSample{50e9, 100e9, 4}, cpuSample{1e9, 160e9, 4}, 0, false},
		{"no time passed", cpuSample{5e9, 100e9, 4}, cpuSample{6e9, 100e9, 4}, 0, false},
		{"no CPU count", cpuSample{5e9, 100e9, 4}, cpuSample{6e9, 160e9, 0}, 0, false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, ok := cores(tt.previous, tt.current)
			if ok != tt.ok || got != tt.want {
				t.Fatalf("cores = %v, %v; want %v, %v", got, ok, tt.want, tt.ok)
			}
		})
	}
}

func TestParseDepth(t *testing.T) {
	got, err := parseDepth([]byte("research|5|2\nchat|0|1\n\nmedia|3|0\nmedia|1|1\n"))
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]laneDepth{"research": {5, 2}, "chat": {0, 1}, "media": {4, 1}}
	if len(got) != len(want) {
		t.Fatalf("depth = %v", got)
	}
	for lane, depth := range want {
		if got[lane] != depth {
			t.Fatalf("%s = %+v, want %+v", lane, got[lane], depth)
		}
	}
	if empty, err := parseDepth(nil); err != nil || len(empty) != 0 {
		t.Fatalf("no jobs = %v, %v", empty, err)
	}
	for _, bad := range []string{"research|5", "research|x|2", "research|5|-1", "a|1|2|3"} {
		if _, err := parseDepth([]byte(bad)); err == nil {
			t.Errorf("parseDepth(%q) accepted malformed output", bad)
		}
	}
}

func TestGroupReplicas(t *testing.T) {
	groups := groupReplicas([]docker.Container{
		{ID: "c3", Names: []string{"/six-library-3"}, State: "running", Labels: map[string]string{labelService: "library", labelNumber: "3"}},
		{ID: "c1", Names: []string{"/six-library-1"}, State: "running", Labels: map[string]string{labelService: "library", labelNumber: "1", labelOneOff: "False"}},
		{ID: "r1", Names: []string{"/six-library-run-abc"}, State: "running", Labels: map[string]string{labelService: "library", labelNumber: "1", labelOneOff: "True"}},
		{ID: "c2", Names: []string{"/six-library-2"}, State: "exited", Labels: map[string]string{labelService: "library", labelNumber: "2"}},
		{ID: "x", Names: []string{"/stray"}, State: "running", Labels: map[string]string{}},
		{ID: "n", Names: []string{"/six-odd"}, State: "running", Labels: map[string]string{labelService: "odd", labelNumber: "?"}},
	})
	if len(groups) != 2 {
		t.Fatalf("groups = %v", groups)
	}
	var order []string
	for _, r := range groups["library"] {
		order = append(order, r.id)
	}
	if !slices.Equal(order, []string{"c1", "r1", "c2", "c3"}) && !slices.Equal(order, []string{"r1", "c1", "c2", "c3"}) {
		t.Fatalf("order = %v", order)
	}
	var active []string
	for _, r := range activeReplicas(groups["library"]) {
		active = append(active, r.name)
	}
	if !slices.Equal(active, []string{"six-library-1", "six-library-3"}) {
		t.Fatalf("active = %v", active)
	}
	if groups["odd"][0].number != 0 {
		t.Fatalf("an unreadable number = %d", groups["odd"][0].number)
	}
}

func TestCloneRequest(t *testing.T) {
	source := docker.ContainerJSON{
		ID:         "0123456789abcdef",
		Name:       "/six-library-1",
		Image:      "sha256:abc",
		Config:     json.RawMessage(`{"Hostname":"0123456789ab","MacAddress":"02:42:ac:11:00:02","Image":"api:local","Env":["A=short","TOKEN=0123456789","PASSWORD=supersecretvalue"],"Labels":{"com.docker.compose.container-number":"1","com.docker.compose.replace":"old","keep":"me"},"StopTimeout":10}`),
		HostConfig: json.RawMessage(`{"ReadonlyRootfs":true}`),
	}
	source.NetworkSettings.Networks = map[string]docker.EndpointSettings{
		"six_backend": {Aliases: []string{"six-library-1", "library", "0123456789ab"}, Links: []string{"a:b"}, DriverOpts: map[string]string{"k": "v"}},
		"six_egress":  {Aliases: []string{"six-library-1", "library"}, GwPriority: 1},
	}
	request, secrets, err := cloneRequest(source, "six-library-4", 4)
	if err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"Hostname", "MacAddress"} {
		if _, ok := request.Config[key]; ok {
			t.Errorf("%s was copied", key)
		}
	}
	var labels map[string]string
	if err := json.Unmarshal(request.Config["Labels"], &labels); err != nil {
		t.Fatal(err)
	}
	if labels["com.docker.compose.container-number"] != "4" || labels["keep"] != "me" || labels["com.docker.compose.replace"] != "" {
		t.Fatalf("labels = %v", labels)
	}
	if string(request.Config["StopTimeout"]) != "10" || string(request.Config["Image"]) != `"api:local"` || string(request.HostConfig) != `{"ReadonlyRootfs":true}` {
		t.Fatalf("request = %+v", request)
	}
	backend := request.Networks["six_backend"]
	if !slices.Equal(backend.Aliases, []string{"six-library-4", "library"}) || backend.Links[0] != "a:b" || backend.DriverOpts["k"] != "v" {
		t.Fatalf("backend endpoint = %+v", backend)
	}
	if egress := request.Networks["six_egress"]; egress.GwPriority != 1 || !slices.Equal(egress.Aliases, []string{"six-library-4", "library"}) {
		t.Fatalf("egress endpoint = %+v", egress)
	}
	if !slices.Equal(source.NetworkSettings.Networks["six_backend"].Aliases, []string{"six-library-1", "library", "0123456789ab"}) {
		t.Fatal("the source's aliases were changed")
	}
	if !slices.Equal(secrets, []string{"supersecretvalue", "0123456789"}) {
		t.Fatalf("secrets = %v", secrets)
	}

	named := source
	named.Config = json.RawMessage(`{"Hostname":"worker","Labels":null}`)
	request, _, err = cloneRequest(named, "six-library-2", 2)
	if err != nil {
		t.Fatal(err)
	}
	if string(request.Config["Hostname"]) != `"worker"` {
		t.Fatalf("an explicit hostname was dropped: %s", request.Config["Hostname"])
	}
	if _, _, err := cloneRequest(docker.ContainerJSON{ID: "x", Config: json.RawMessage(`[]`)}, "n", 2); err == nil {
		t.Fatal("an unreadable configuration was accepted")
	}
}

func TestScrub(t *testing.T) {
	secrets := []string{"supersecretvalue", "secretvalue"}
	err := errors.New("bad env PASSWORD=supersecretvalue and secretvalue")
	scrubbed := scrub(err, secrets)
	if scrubbed.Error() != "bad env PASSWORD=[redacted] and [redacted]" {
		t.Fatalf("scrubbed = %q", scrubbed.Error())
	}
	if !errors.Is(scrubbed, err) {
		t.Fatal("the scrubbed error does not wrap the original")
	}
	clean := errors.New("no such image")
	if scrub(clean, secrets) != clean {
		t.Fatal("an error without secrets was wrapped")
	}
	if scrub(nil, secrets) != nil {
		t.Fatal("nil became an error")
	}
}

func TestStopTimeout(t *testing.T) {
	for config, want := range map[string]string{
		`{"StopTimeout":310}`: "5m10s",
		`{"StopTimeout":0}`:   "0s",
		`{}`:                  "10s",
		`{"StopTimeout":-1}`:  "10s",
	} {
		got, err := stopTimeout(docker.ContainerJSON{Config: json.RawMessage(config)})
		if err != nil || got.String() != want {
			t.Errorf("stopTimeout(%s) = %s, %v; want %s", config, got, err, want)
		}
	}
	if _, err := stopTimeout(docker.ContainerJSON{Name: "/x", Config: json.RawMessage(`"bad"`)}); err == nil || !strings.Contains(err.Error(), "/x") {
		t.Fatalf("an unreadable configuration: %v", err)
	}
}

func TestWorkerLanesCoverEveryQueueService(t *testing.T) {
	lanes := WorkerLanes()
	seen := map[string]string{}
	for _, svc := range DefaultServices() {
		if svc.Signal != "queue" {
			continue
		}
		if len(lanes[svc.Name]) == 0 {
			t.Fatalf("%s has no lanes", svc.Name)
		}
		for _, lane := range lanes[svc.Name] {
			if other, ok := seen[lane]; ok {
				t.Fatalf("lane %s belongs to %s and %s", lane, other, svc.Name)
			}
			seen[lane] = svc.Name
		}
	}
	if len(seen) != 6 {
		t.Fatalf("lanes = %v, want the six production lanes", seen)
	}
}

func TestCloneRequestRefusesFixedHostPorts(t *testing.T) {
	source := docker.ContainerJSON{
		ID:     "0123456789abcdef",
		Name:   "/six-proxy-1",
		Config: json.RawMessage(`{"Labels":{}}`),
	}
	source.HostConfig = json.RawMessage(`{"PortBindings":{"80/tcp":[{"HostIp":"0.0.0.0","HostPort":"80"}]}}`)
	if _, _, err := cloneRequest(source, "six-proxy-2", 2); err == nil || !strings.Contains(err.Error(), "six-proxy-1 publishes 80/tcp on host port 80") {
		t.Fatalf("a fixed host port was cloned: %v", err)
	}
	source.HostConfig = json.RawMessage(`{"PortBindings":{"80/tcp":[{"HostIp":"127.0.0.1","HostPort":""}]}}`)
	if _, _, err := cloneRequest(source, "six-proxy-2", 2); err != nil {
		t.Fatalf("a dynamic host port was refused: %v", err)
	}
	source.HostConfig = json.RawMessage(`"bad"`)
	if _, _, err := cloneRequest(source, "six-proxy-2", 2); err == nil {
		t.Fatal("an unreadable host configuration was accepted")
	}
}
