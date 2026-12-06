package docker

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/dockertest"
)

func TestVersionNegotiation(t *testing.T) {
	tests := []struct {
		name     string
		newest   string
		oldest   string
		want     string
		mentions string
	}{
		{"the daemon of this release", "1.52", "1.44", "1.52", ""},
		{"a newer daemon", "1.60", "1.44", "1.52", ""},
		{"an older daemon", "1.47", "1.24", "1.47", ""},
		{"the oldest supported daemon", "1.44", "1.24", "1.44", ""},
		{"a daemon too old", "1.43", "1.12", "", "needs 1.44"},
		{"a daemon that dropped our version", "1.70", "1.60", "", "requires API 1.60"},
		{"an unreadable version", "latest", "1.44", "", "unreadable API version"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			daemon := dockertest.New(t)
			daemon.SetVersion(tt.newest, tt.oldest)
			got, err := New(daemon.Socket).Version(t.Context())
			if tt.mentions != "" {
				if err == nil || !strings.Contains(err.Error(), tt.mentions) {
					t.Fatalf("Version = %q, %v; want an error mentioning %q", got, err, tt.mentions)
				}
				return
			}
			if err != nil || got != tt.want {
				t.Fatalf("Version = %q, %v; want %q", got, err, tt.want)
			}
		})
	}
}

func TestVersionIsNegotiatedOnceAndRetriedAfterAFailure(t *testing.T) {
	daemon := dockertest.New(t)
	client := New(daemon.Socket)
	daemon.Fail("GET /version", http.StatusInternalServerError, "starting up")
	if _, err := client.ListContainers(t.Context(), false); err == nil {
		t.Fatal("a failed negotiation did not fail the request")
	}
	daemon.Fail("GET /version", 0, "")
	for range 3 {
		if _, err := client.ListContainers(t.Context(), false); err != nil {
			t.Fatal(err)
		}
	}
	if got := daemon.Count("GET /version"); got != 2 {
		t.Fatalf("the version was requested %d times, want 2", got)
	}
	for _, request := range daemon.Requests() {
		if request.Pattern == "GET /containers/json" && request.Version != "1.52" {
			t.Fatalf("request used API %q", request.Version)
		}
	}
}

func TestListContainers(t *testing.T) {
	daemon := dockertest.New(t)
	daemon.Add(&dockertest.Container{Name: "six-library-1", Labels: map[string]string{"com.docker.compose.project": "six", "com.docker.compose.service": "library"}})
	daemon.Add(&dockertest.Container{Name: "six-library-2", State: "exited", Labels: map[string]string{"com.docker.compose.project": "six", "com.docker.compose.service": "library"}})
	daemon.Add(&dockertest.Container{Name: "other-library-1", Labels: map[string]string{"com.docker.compose.project": "other", "com.docker.compose.service": "library"}})
	client := New(daemon.Socket)

	running, err := client.ListContainers(t.Context(), false, "com.docker.compose.project=six")
	if err != nil {
		t.Fatal(err)
	}
	if names := containerNames(running); !slices.Equal(names, []string{"six-library-1"}) {
		t.Fatalf("running containers = %v", names)
	}
	all, err := client.ListContainers(t.Context(), true, "com.docker.compose.project=six", "com.docker.compose.service")
	if err != nil {
		t.Fatal(err)
	}
	if names := containerNames(all); !slices.Equal(names, []string{"six-library-1", "six-library-2"}) {
		t.Fatalf("all containers = %v", names)
	}
	if all[1].State != "exited" || all[1].Labels["com.docker.compose.service"] != "library" {
		t.Fatalf("second container = %+v", all[1])
	}
	requests := daemon.Requests()
	last := requests[len(requests)-1]
	if last.Query.Get("all") != "true" || last.Query.Get("filters") != `{"label":["com.docker.compose.project=six","com.docker.compose.service"]}` {
		t.Fatalf("query = %v", last.Query)
	}
	if (Container{}).Name() != "" {
		t.Fatal("a container without names has a name")
	}
}

func containerNames(containers []Container) []string {
	names := make([]string, len(containers))
	for i, c := range containers {
		names[i] = c.Name()
	}
	return names
}

func TestContainerLifecycle(t *testing.T) {
	daemon := dockertest.New(t)
	daemon.SetImage("six-api:local", "sha256:"+strings.Repeat("a", 64))
	client := New(daemon.Socket)
	ctx := t.Context()

	request := CreateRequest{
		Config: map[string]json.RawMessage{
			"Image":  json.RawMessage(`"six-api:local"`),
			"Env":    json.RawMessage(`["SIX_SERVICE=library"]`),
			"Labels": json.RawMessage(`{"com.docker.compose.service":"library"}`),
		},
		HostConfig: json.RawMessage(`{"ReadonlyRootfs":true,"NetworkMode":"six_backend"}`),
		Networks: map[string]EndpointSettings{
			"six_backend": {Aliases: []string{"six-library-2", "library"}},
			"six_egress":  {Aliases: []string{"six-library-2", "library"}, GwPriority: 1},
		},
	}
	id, err := client.CreateContainer(ctx, "six-library-2", request)
	if err != nil {
		t.Fatal(err)
	}
	created := daemon.Get(id)
	if created == nil || created.Name != "six-library-2" || created.State != "created" {
		t.Fatalf("created container = %+v", created)
	}
	if created.HostConfig["ReadonlyRootfs"] != true || created.Config["Env"] == nil {
		t.Fatalf("configuration did not arrive: %+v %+v", created.Config, created.HostConfig)
	}
	if created.Networks["six_egress"].GwPriority != 1 || !slices.Equal(created.Networks["six_backend"].Aliases, []string{"six-library-2", "library"}) {
		t.Fatalf("networks = %+v", created.Networks)
	}
	if _, err := client.CreateContainer(ctx, "six-library-2", request); !IsConflict(err) {
		t.Fatalf("a second container with the same name: %v", err)
	}

	for range 2 {
		if err := client.StartContainer(ctx, id); err != nil {
			t.Fatalf("start: %v", err)
		}
	}
	inspected, err := client.InspectContainer(ctx, "six-library-2")
	if err != nil {
		t.Fatal(err)
	}
	if inspected.ID != id || !inspected.State.Running || inspected.Name != "/six-library-2" {
		t.Fatalf("inspect = %+v", inspected)
	}
	if err := client.RemoveContainer(ctx, id, false); !IsConflict(err) {
		t.Fatalf("removing a running container without force: %v", err)
	}
	for range 2 {
		if err := client.StopContainer(ctx, id, 310*time.Second); err != nil {
			t.Fatalf("stop: %v", err)
		}
	}
	if got := daemon.Get(id).StopTimeouts; !slices.Equal(got, []int{310, 310}) {
		t.Fatalf("stop timeouts = %v", got)
	}
	if err := client.RemoveContainer(ctx, id, false); err != nil {
		t.Fatal(err)
	}
	removal := daemon.Requests()[len(daemon.Requests())-1]
	if removal.Pattern != "DELETE /containers/{id}" || removal.Query.Get("v") != "true" || removal.Query.Has("force") {
		t.Fatalf("removal = %s %v", removal.Pattern, removal.Query)
	}
	if _, err := client.InspectContainer(ctx, id); !IsNotFound(err) {
		t.Fatalf("inspecting a removed container: %v", err)
	}
	if err := client.RemoveContainer(ctx, id, true); !IsNotFound(err) {
		t.Fatalf("removing a removed container: %v", err)
	}
}

func TestForcedRemoval(t *testing.T) {
	daemon := dockertest.New(t)
	running := daemon.Add(&dockertest.Container{Name: "six-library-3"})
	if err := New(daemon.Socket).RemoveContainer(t.Context(), running.ID, true); err != nil {
		t.Fatal(err)
	}
	if daemon.Get(running.ID) != nil {
		t.Fatal("the container is still there")
	}
}

func TestCreateRequestLaysOutTheBody(t *testing.T) {
	data, err := json.Marshal(CreateRequest{
		Config:   map[string]json.RawMessage{"Image": json.RawMessage(`"x"`), "StopTimeout": json.RawMessage(`310`)},
		Networks: map[string]EndpointSettings{"net": {}},
	})
	if err != nil {
		t.Fatal(err)
	}
	var body map[string]json.RawMessage
	if err := json.Unmarshal(data, &body); err != nil {
		t.Fatal(err)
	}
	if string(body["Image"]) != `"x"` || string(body["StopTimeout"]) != "310" {
		t.Fatalf("body = %s", data)
	}
	if _, ok := body["HostConfig"]; ok {
		t.Fatalf("an empty host configuration was sent: %s", data)
	}
	if string(body["NetworkingConfig"]) != `{"EndpointsConfig":{"net":{}}}` {
		t.Fatalf("networking = %s", body["NetworkingConfig"])
	}
}

func TestStatsInfoAndImages(t *testing.T) {
	daemon := dockertest.New(t)
	container := daemon.Add(&dockertest.Container{
		Name: "six-library-1", CPUUsage: 3_000_000_000, SystemUsage: 90_000_000_000, OnlineCPUs: 4,
		MemoryUsage: 300 << 20, InactiveFile: 20 << 20,
	})
	daemon.SetMemTotal(8 << 30)
	daemon.SetImage("ghcr.io/somnaiseresearch/community-api:v1@sha256:"+strings.Repeat("b", 64), "sha256:"+strings.Repeat("c", 64))
	client := New(daemon.Socket)

	stats, err := client.ContainerStats(t.Context(), container.ID)
	if err != nil {
		t.Fatal(err)
	}
	if stats.CPUStats.CPUUsage.TotalUsage != 3_000_000_000 || stats.CPUStats.SystemUsage != 90_000_000_000 || stats.CPUs() != 4 {
		t.Fatalf("cpu = %+v", stats.CPUStats)
	}
	if stats.MemoryUsed() != 280<<20 {
		t.Fatalf("memory used = %d", stats.MemoryUsed())
	}
	last := daemon.Requests()[len(daemon.Requests())-1]
	if last.Query.Get("stream") != "false" || last.Query.Get("one-shot") != "true" {
		t.Fatalf("stats query = %v", last.Query)
	}
	info, err := client.Info(t.Context())
	if err != nil || info.MemTotal != 8<<30 || info.NCPU != 8 {
		t.Fatalf("info = %+v, %v", info, err)
	}
	id, err := client.ImageID(t.Context(), "ghcr.io/somnaiseresearch/community-api:v1@sha256:"+strings.Repeat("b", 64))
	if err != nil || id != "sha256:"+strings.Repeat("c", 64) {
		t.Fatalf("image id = %q, %v", id, err)
	}
	if _, err := client.ImageID(t.Context(), "missing:latest"); !IsNotFound(err) {
		t.Fatalf("a missing image: %v", err)
	}
}

func TestStatsHelpers(t *testing.T) {
	var v2 Stats
	v2.MemoryStats.Usage = 100
	v2.MemoryStats.Stats = map[string]uint64{"inactive_file": 30}
	var v1 Stats
	v1.MemoryStats.Usage = 100
	v1.MemoryStats.Stats = map[string]uint64{"total_inactive_file": 40, "inactive_file": 10}
	var cacheOnly Stats
	cacheOnly.MemoryStats.Usage = 100
	cacheOnly.MemoryStats.Stats = map[string]uint64{"inactive_file": 150}
	var bare Stats
	bare.MemoryStats.Usage = 100
	for name, tt := range map[string]struct {
		stats Stats
		want  uint64
	}{"cgroup v2": {v2, 70}, "cgroup v1": {v1, 60}, "more cache than usage": {cacheOnly, 100}, "no statistics": {bare, 100}} {
		if got := tt.stats.MemoryUsed(); got != tt.want {
			t.Errorf("%s: MemoryUsed = %d, want %d", name, got, tt.want)
		}
	}
	var old Stats
	old.CPUStats.CPUUsage.PercpuUsage = []uint64{1, 2, 3}
	if old.CPUs() != 3 {
		t.Fatalf("CPUs without online_cpus = %d", old.CPUs())
	}
}

func TestExec(t *testing.T) {
	daemon := dockertest.New(t)
	database := daemon.Add(&dockertest.Container{Name: "six-postgres-1"})
	stopped := daemon.Add(&dockertest.Container{Name: "six-postgres-2", State: "exited"})
	var got dockertest.Exec
	daemon.SetExec(func(_ *dockertest.Container, exec dockertest.Exec) (string, string, int) {
		got = exec
		return "research|5|2\nchat|0|1\n", "warning\n", 0
	})
	client := New(daemon.Socket)
	result, err := client.Exec(t.Context(), database.ID, ExecConfig{
		Cmd: []string{"psql", "-At", "-c", "SELECT 1"}, User: "postgres", Env: []string{"PGCONNECT_TIMEOUT=5"},
	})
	if err != nil {
		t.Fatal(err)
	}
	if string(result.Stdout) != "research|5|2\nchat|0|1\n" || string(result.Stderr) != "warning\n" || result.ExitCode != 0 {
		t.Fatalf("result = %+v", result)
	}
	if got.User != "postgres" || !slices.Equal(got.Cmd, []string{"psql", "-At", "-c", "SELECT 1"}) || !slices.Equal(got.Env, []string{"PGCONNECT_TIMEOUT=5"}) {
		t.Fatalf("exec ran %+v", got)
	}
	for _, request := range daemon.Requests() {
		if request.Pattern == "POST /exec/{id}/start" && (request.Header.Get("Upgrade") != "tcp" || request.Header.Get("Connection") != "Upgrade") {
			t.Fatalf("exec start without an upgrade: %v", request.Header)
		}
	}

	daemon.SetExec(func(*dockertest.Container, dockertest.Exec) (string, string, int) {
		return "", "psql: error: connection refused\n", 2
	})
	result, err = client.Exec(t.Context(), database.ID, ExecConfig{Cmd: []string{"psql"}, User: "postgres"})
	if err != nil || result.ExitCode != 2 || !strings.Contains(string(result.Stderr), "connection refused") {
		t.Fatalf("failing command = %+v, %v", result, err)
	}
	if _, err := client.Exec(t.Context(), stopped.ID, ExecConfig{Cmd: []string{"true"}}); !IsConflict(err) || !IsClientError(err) {
		t.Fatalf("exec in a stopped container: %v", err)
	}
}

func TestExecFailsWithoutAStream(t *testing.T) {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /version", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"ApiVersion":"1.52","MinAPIVersion":"1.44"}`)
	})
	mux.HandleFunc("POST /v1.52/containers/{id}/exec", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusCreated)
		_, _ = io.WriteString(w, `{"Id":"e1"}`)
	})
	mux.HandleFunc("POST /v1.52/exec/e1/start", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
	})
	client := New(dockertest.Serve(t, mux))
	if _, err := client.Exec(t.Context(), "db", ExecConfig{Cmd: []string{"true"}}); err == nil || !strings.Contains(err.Error(), "expected a stream") {
		t.Fatalf("Exec = %v, want an error about the missing stream", err)
	}
}

func TestExecStopsWaitingAtTheDeadline(t *testing.T) {
	release := make(chan struct{})
	t.Cleanup(func() { close(release) })
	mux := http.NewServeMux()
	mux.HandleFunc("GET /version", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"ApiVersion":"1.52","MinAPIVersion":"1.44"}`)
	})
	mux.HandleFunc("POST /v1.52/containers/{id}/exec", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusCreated)
		_, _ = io.WriteString(w, `{"Id":"e1"}`)
	})
	mux.HandleFunc("POST /v1.52/exec/e1/start", func(w http.ResponseWriter, r *http.Request) {
		connection, buffered, err := http.NewResponseController(w).Hijack()
		if err != nil {
			return
		}
		defer connection.Close()
		_, _ = buffered.WriteString("HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\n")
		_ = buffered.Flush()
		<-release
	})
	client := New(dockertest.Serve(t, mux))
	ctx, cancel := context.WithTimeout(t.Context(), 200*time.Millisecond)
	defer cancel()
	started := time.Now()
	_, err := client.Exec(ctx, "db", ExecConfig{Cmd: []string{"sleep", "60"}})
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("Exec = %v, want the deadline", err)
	}
	if elapsed := time.Since(started); elapsed > 5*time.Second {
		t.Fatalf("Exec returned after %s", elapsed)
	}
}

func TestExecWaitsForTheExitCode(t *testing.T) {
	polls := 0
	mux := http.NewServeMux()
	mux.HandleFunc("GET /version", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"ApiVersion":"1.52","MinAPIVersion":"1.44"}`)
	})
	mux.HandleFunc("POST /v1.52/containers/{id}/exec", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusCreated)
		_, _ = io.WriteString(w, `{"Id":"e1"}`)
	})
	mux.HandleFunc("POST /v1.52/exec/e1/start", func(w http.ResponseWriter, _ *http.Request) {
		connection, buffered, err := http.NewResponseController(w).Hijack()
		if err != nil {
			return
		}
		defer connection.Close()
		_, _ = buffered.WriteString("HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\n")
		_ = buffered.Flush()
	})
	mux.HandleFunc("GET /v1.52/exec/e1/json", func(w http.ResponseWriter, _ *http.Request) {
		polls++
		if polls < 3 {
			_, _ = io.WriteString(w, `{"Running":true,"ExitCode":null}`)
			return
		}
		_, _ = io.WriteString(w, `{"Running":false,"ExitCode":7}`)
	})
	result, err := New(dockertest.Serve(t, mux)).Exec(t.Context(), "db", ExecConfig{Cmd: []string{"false"}})
	if err != nil || result.ExitCode != 7 || polls != 3 {
		t.Fatalf("Exec = %+v, %v after %d polls", result, err, polls)
	}
}

func frame(stream byte, payload string) []byte {
	header := make([]byte, 8, 8+len(payload))
	header[0] = stream
	binary.BigEndian.PutUint32(header[4:], uint32(len(payload)))
	return append(header, payload...)
}

func TestDemultiplex(t *testing.T) {
	tests := []struct {
		name       string
		stream     []byte
		stdout     string
		stderr     string
		errMention string
	}{
		{"empty", nil, "", "", ""},
		{"interleaved", slices.Concat(frame(1, "a"), frame(2, "b"), frame(1, "c")), "ac", "b", ""},
		{"stdin frames count as stdout", frame(0, "x"), "x", "", ""},
		{"an empty frame", slices.Concat(frame(1, ""), frame(1, "y")), "y", "", ""},
		{"a daemon error", slices.Concat(frame(1, "a"), frame(3, "exec failed: no such file\n")), "a", "", "exec failed: no such file"},
		{"an unknown stream", frame(9, "z"), "", "", "unknown output stream 9"},
		{"a truncated header", []byte{1, 0, 0}, "", "", "read the output stream"},
		{"a truncated payload", frame(1, "abcdef")[:10], "", "", "read the output stream"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			err := demultiplex(bytes.NewReader(tt.stream), &stdout, &stderr)
			if tt.errMention != "" {
				if err == nil || !strings.Contains(err.Error(), tt.errMention) {
					t.Fatalf("demultiplex = %v, want an error mentioning %q", err, tt.errMention)
				}
			} else if err != nil {
				t.Fatal(err)
			}
			if tt.errMention == "" && (stdout.String() != tt.stdout || stderr.String() != tt.stderr) {
				t.Fatalf("stdout %q stderr %q", stdout.String(), stderr.String())
			}
		})
	}
}

func TestCappedBufferKeepsTheBeginning(t *testing.T) {
	buffer := &cappedBuffer{limit: 5}
	for _, chunk := range []string{"abc", "defg", "hij"} {
		if n, err := buffer.Write([]byte(chunk)); n != len(chunk) || err != nil {
			t.Fatalf("Write(%q) = %d, %v", chunk, n, err)
		}
	}
	if string(buffer.Bytes()) != "abcde" {
		t.Fatalf("buffer = %q", buffer.Bytes())
	}
}

func TestErrorAnswers(t *testing.T) {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /version", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"ApiVersion":"1.52","MinAPIVersion":"1.44"}`)
	})
	mux.HandleFunc("GET /v1.52/containers/json", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `not json`)
	})
	mux.HandleFunc("GET /v1.52/containers/plain/json", func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "plain text failure", http.StatusInternalServerError)
	})
	mux.HandleFunc("GET /v1.52/containers/empty/json", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	})
	client := New(dockertest.Serve(t, mux))
	if _, err := client.ListContainers(t.Context(), false); err == nil || !strings.Contains(err.Error(), "decode the answer") {
		t.Fatalf("an unreadable answer: %v", err)
	}
	_, err := client.InspectContainer(t.Context(), "plain")
	var apiErr *Error
	if !errors.As(err, &apiErr) || apiErr.Status != http.StatusInternalServerError || apiErr.Message != "plain text failure" {
		t.Fatalf("a plain-text error: %#v", err)
	}
	if !strings.Contains(err.Error(), "docker GET /v1.52/containers/plain/json: plain text failure (status 500)") {
		t.Fatalf("message = %q", err.Error())
	}
	if _, err := client.InspectContainer(t.Context(), "empty"); err == nil || !strings.Contains(err.Error(), "Service Unavailable") {
		t.Fatalf("an empty error: %v", err)
	}
	if IsNotFound(errors.New("other")) || IsConflict(nil) || IsClientError(errors.New("timeout")) {
		t.Fatal("a foreign error was classified")
	}
	if IsClientError(&Error{Status: http.StatusInternalServerError}) || !IsClientError(&Error{Status: http.StatusNotFound}) {
		t.Fatal("a status was misclassified")
	}
}

func TestRequestsWithoutDeadlineTimeOut(t *testing.T) {
	release := make(chan struct{})
	t.Cleanup(func() { close(release) })
	mux := http.NewServeMux()
	mux.HandleFunc("GET /version", func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, `{"ApiVersion":"1.52","MinAPIVersion":"1.44"}`)
	})
	mux.HandleFunc("GET /v1.52/info", func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-release:
		case <-r.Context().Done():
		}
	})
	client := New(dockertest.Serve(t, mux))
	client.timeout = 100 * time.Millisecond
	if _, err := client.Info(context.Background()); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("Info = %v, want a timeout", err)
	}
}

func TestUnreachableDaemon(t *testing.T) {
	client := New(t.TempDir() + "/missing.sock")
	if _, err := client.Info(t.Context()); err == nil || !strings.Contains(err.Error(), "docker GET /version") {
		t.Fatalf("Info = %v", err)
	}
}

func TestEscapePath(t *testing.T) {
	tests := map[string]string{
		"postgres:16-alpine":            "postgres:16-alpine",
		"ghcr.io/org/api:v1@sha256:abc": "ghcr.io/org/api:v1@sha256:abc",
		"odd name?#":                    "odd%20name%3F%23",
	}
	for in, want := range tests {
		if got := escapePath(in); got != want {
			t.Errorf("escapePath(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestUpgradeAnswerIsReadFromTheConnection(t *testing.T) {
	daemon := dockertest.New(t)
	database := daemon.Add(&dockertest.Container{Name: "six-postgres-1"})
	big := strings.Repeat("x", MaxExecOutput+100)
	daemon.SetExec(func(*dockertest.Container, dockertest.Exec) (string, string, int) { return big, "", 0 })
	result, err := New(daemon.Socket).Exec(t.Context(), database.ID, ExecConfig{Cmd: []string{"cat"}})
	if err != nil {
		t.Fatal(err)
	}
	if len(result.Stdout) != MaxExecOutput {
		t.Fatalf("kept %d bytes of output, want %d", len(result.Stdout), MaxExecOutput)
	}
}
