package scaler

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/dockertest"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
)

func TestWorkerScalesUpOnABacklogAndDownWhenIdle(t *testing.T) {
	h := newHarness(t)
	h.setQueue("research", 10, 2)
	h.setQueue("chat", 9, 0)
	h.tick()
	if got := h.lastDecision("worker-research"); got["code"] != string(policy.Rising) || got["queued"] != 10.0 || got["running"] != 2.0 {
		t.Fatalf("first decision = %v", got)
	}
	h.tick()
	if got := h.replicas("worker-research"); !slices.Equal(got, []string{"six-worker-research-1", "six-worker-research-2"}) {
		t.Fatalf("replicas = %v", got)
	}
	up := h.lastDecision("worker-research")
	if up["action"] != "up" || up["current"] != 1.0 || up["desired"] != 2.0 || up["signal"] != "queue" ||
		!strings.Contains(up["reason"].(string), "10 jobs queued, more than 2 per replica for 2 intervals") {
		t.Fatalf("scale-up decision = %v", up)
	}
	scaled := h.logs.entries("scaled up")
	if len(scaled) != 1 || scaled[0]["container"] != "six-worker-research-2" || scaled[0]["replicas"] != 2.0 {
		t.Fatalf("scaled up log = %v", scaled)
	}
	if got := h.replicas("worker-chat"); len(got) != 0 {
		t.Fatalf("worker-chat has no replica, but %v run", got)
	}

	h.setQueue("research", 0, 1)
	for range 20 {
		h.tick()
		if got := h.replicas("worker-research"); len(got) != 2 {
			t.Fatalf("scaled down before the window ended: %v", got)
		}
	}
	h.tick()
	if got := h.replicas("worker-research"); !slices.Equal(got, []string{"six-worker-research-1"}) {
		t.Fatalf("replicas after the window = %v", got)
	}
	if h.daemon.Get("six-worker-research-2") != nil {
		t.Fatal("the stopped replica was not removed")
	}
	if timeouts := h.daemon.Get("six-worker-research-1").StopTimeouts; len(timeouts) != 0 {
		t.Fatalf("replica 1 was stopped: %v", timeouts)
	}
	down := h.lastDecision("worker-research")
	if down["action"] != "down" || down["code"] != string(policy.Underused) || down["desired"] != 1.0 {
		t.Fatalf("scale-down decision = %v", down)
	}
	stopping := h.logs.entries("stopping a replica")
	if len(stopping) != 1 || stopping[0]["grace_period"] != "5m10s" {
		t.Fatalf("stop log = %v", stopping)
	}
	for _, request := range h.daemon.Requests() {
		if request.Pattern == "POST /containers/{id}/stop" && request.Query.Get("t") != "310" {
			t.Fatalf("stopped with t=%s, want the stop_grace_period of 310", request.Query.Get("t"))
		}
	}
}

func TestReplicaIsACopyOfReplicaOne(t *testing.T) {
	h := newHarness(t)
	h.setQueue("research", 10, 2)
	h.tick()
	h.tick()
	source := h.daemon.Get("six-worker-research-1")
	clone := h.daemon.Get("six-worker-research-2")
	if clone == nil || clone.State != "running" {
		t.Fatalf("clone = %+v", clone)
	}
	if clone.ImageRef != apiImage || clone.ImageID != apiImageID {
		t.Fatalf("clone image = %s %s", clone.ImageRef, clone.ImageID)
	}
	wantLabels := map[string]string{
		labelProject:                     project,
		labelService:                     "worker-research",
		labelNumber:                      "2",
		labelOneOff:                      "False",
		"com.docker.compose.config-hash": "hash-of-worker-research",
	}
	if fmt.Sprint(clone.Labels) != fmt.Sprint(wantLabels) {
		t.Fatalf("labels = %v, want %v", clone.Labels, wantLabels)
	}
	if _, ok := clone.Config["Hostname"]; ok {
		t.Fatalf("the clone inherited replica 1's hostname %v", clone.Config["Hostname"])
	}
	for _, key := range []string{"Env", "Cmd", "Healthcheck", "StopSignal", "StopTimeout", "User"} {
		if got, want := jsonOf(t, clone.Config[key]), jsonOf(t, source.Config[key]); got != want {
			t.Errorf("%s = %s, want %s", key, got, want)
		}
	}
	if got, want := jsonOf(t, clone.HostConfig), jsonOf(t, source.HostConfig); got != want {
		t.Errorf("host configuration = %s, want %s", got, want)
	}
	wantNetworks := map[string]dockertest.Endpoint{
		"six_backend": {Aliases: []string{"six-worker-research-2", "worker-research"}},
		"six_egress":  {Aliases: []string{"six-worker-research-2", "worker-research"}, GwPriority: 1},
	}
	if got, want := jsonOf(t, clone.Networks), jsonOf(t, wantNetworks); got != want {
		t.Errorf("networks = %s, want %s", got, want)
	}
}

func jsonOf(t *testing.T, value any) string {
	t.Helper()
	data, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func TestAPIServiceScalesOnCPU(t *testing.T) {
	h := newHarness(t)
	h.load(0.9, "six-library-1")
	h.tick()
	if got := h.lastDecision("library"); got["code"] != string(policy.NoSignal) {
		t.Fatalf("the first interval has no previous sample, but decided %v", got)
	}
	h.load(0.9, "six-library-1")
	h.tick()
	if got := h.lastDecision("library"); got["code"] != string(policy.Rising) || got["cpu_cores_per_replica"] != 0.9 {
		t.Fatalf("second decision = %v", got)
	}
	h.load(0.9, "six-library-1")
	h.tick()
	if got := h.replicas("library"); !slices.Equal(got, []string{"six-library-1", "six-library-2"}) {
		t.Fatalf("replicas = %v", got)
	}
	h.daemon.Update("six-library-2", func(c *dockertest.Container) {
		c.OnlineCPUs, c.SystemUsage = cpusOnHost, 1_000_000_000_000
	})
	for range 22 {
		h.load(0.05, "six-library-1", "six-library-2")
		h.tick()
	}
	if got := h.replicas("library"); !slices.Equal(got, []string{"six-library-1"}) {
		t.Fatalf("replicas after a quiet window = %v", got)
	}
	if timeouts := h.daemon.Get("six-library-1").StopTimeouts; len(timeouts) != 0 {
		t.Fatalf("replica 1 was stopped: %v", timeouts)
	}
	for _, request := range h.daemon.Requests() {
		if request.Pattern == "POST /containers/{id}/stop" && request.Query.Get("t") != "10" {
			t.Fatalf("an API replica was stopped with t=%s, want the default 10", request.Query.Get("t"))
		}
	}
}

func TestCPUIsAveragedOverReplicas(t *testing.T) {
	h := newHarness(t)
	h.add("library", 2, nil)
	h.load(0, "six-library-1", "six-library-2")
	h.tick()
	h.load(1.2, "six-library-1")
	h.load(0.2, "six-library-2")
	h.tick()
	if got := h.lastDecision("library"); got["cpu_cores_per_replica"] != 0.7 || got["code"] != string(policy.Steady) {
		t.Fatalf("decision = %v", got)
	}
}

func TestScaleDownTakesTheHighestRunningReplica(t *testing.T) {
	h := newHarness(t, func(cfg *Config) {
		cfg.Services = []policy.Service{{Name: "library", Signal: policy.CPU, Min: 1, Max: 1}}
	})
	h.add("library", 2, nil)
	h.add("library", 3, nil)
	h.add("library", 5, func(c *dockertest.Container) { c.State = "exited" })
	h.add("library", 4, func(c *dockertest.Container) { c.State = "paused" })
	h.tick()
	if got := h.replicas("library"); !slices.Equal(got, []string{"six-library-1", "six-library-2", "six-library-4"}) {
		t.Fatalf("after the first scale-down: %v", got)
	}
	for range 45 {
		h.tick()
	}
	if got := h.replicas("library"); !slices.Equal(got, []string{"six-library-1", "six-library-4"}) {
		t.Fatalf("after the cooldowns: %v", got)
	}
	if got := h.lastDecision("library"); got["code"] != string(policy.AboveMaximum) {
		t.Fatalf("a paused replica above the maximum: %v", got)
	}
	if scaled := h.logs.entries("scale down failed"); len(scaled) == 0 || !strings.Contains(scaled[0]["error"].(string), "no running replica besides replica 1") {
		t.Fatalf("failures = %v", scaled)
	}
	if h.daemon.Get("six-library-5").State != "exited" {
		t.Fatal("an exited replica was touched")
	}
}

func TestMemoryGuard(t *testing.T) {
	h := newHarness(t)
	h.daemon.SetMemTotal(2 << 30)
	h.setQueue("research", 10, 2)
	h.tick()
	h.tick()
	if got := h.replicas("worker-research"); len(got) != 1 {
		t.Fatalf("scaled up despite the memory guard: %v", got)
	}
	refused := h.lastDecision("worker-research")
	if refused["level"] != "WARN" || refused["code"] != string(policy.MemoryGuard) || refused["action"] != "hold" ||
		!strings.Contains(refused["reason"].(string), "less than the 1.0 GiB reserve") {
		t.Fatalf("refusal = %v", refused)
	}
	if h.daemon.Count("POST /containers/create") != 0 {
		t.Fatal("a container was created")
	}
	h.daemon.SetMemTotal(64 << 30)
	h.tick()
	if got := h.replicas("worker-research"); len(got) != 2 {
		t.Fatalf("the guard still blocks with enough memory: %v", got)
	}
}

func TestMemoryGuardCountsScaleUpsOfTheSameInterval(t *testing.T) {
	h := newHarness(t)
	h.add("worker-chat", 1, nil)
	containers := len(h.daemon.Names())
	h.daemon.SetMemTotal(uint64(containers)*(300<<20) + (1 << 30) + (400 << 20))
	h.setQueue("research", 10, 2)
	h.setQueue("chat", 10, 2)
	h.tick()
	h.tick()
	if research, chat := h.replicas("worker-research"), h.replicas("worker-chat"); len(research)+len(chat) != 3 {
		t.Fatalf("memory for one more replica allowed %v and %v", research, chat)
	}
	if got := h.lastDecision("worker-research"); got["code"] != string(policy.MemoryGuard) {
		t.Fatalf("the second scale-up of the interval = %v", got)
	}
}

func TestMemoryGuardWithoutMemoryInformation(t *testing.T) {
	h := newHarness(t)
	h.daemon.Fail("GET /info", http.StatusInternalServerError, "no info")
	h.setQueue("research", 10, 2)
	h.tick()
	h.tick()
	if got := h.lastDecision("worker-research"); got["code"] != string(policy.MemoryGuard) || !strings.Contains(got["reason"].(string), "could not be read") {
		t.Fatalf("decision = %v", got)
	}
	if h.daemon.Count("POST /containers/create") != 0 {
		t.Fatal("scaled up without knowing the memory")
	}
}

func TestStudiesAndUnmanagedServicesAreNeverTouched(t *testing.T) {
	h := newHarness(t)
	for range 4 {
		h.load(3, "six-studies-1", "six-latex-1", "six-postgres-1")
		h.tick()
	}
	for _, service := range []string{"studies", "latex", "postgres", "autoscaler"} {
		if got := h.replicas(service); len(got) != 1 {
			t.Errorf("%s replicas = %v", service, got)
		}
		if len(h.decisions(service)) != 0 {
			t.Errorf("%s got decisions", service)
		}
	}
	if slices.ContainsFunc(DefaultServices(), func(s policy.Service) bool { return s.Name == "studies" }) {
		t.Fatal("studies is a default service")
	}
}

func TestStoppedServicesStayStopped(t *testing.T) {
	h := newHarness(t)
	h.daemon.Update("six-worker-research-1", func(c *dockertest.Container) { c.State = "exited" })
	h.setQueue("research", 50, 0)
	for range 4 {
		h.tick()
	}
	if got := h.lastDecision("worker-research"); got["code"] != string(policy.NotRunning) {
		t.Fatalf("decision = %v", got)
	}
	if h.daemon.Count("POST /containers/create") != 0 {
		t.Fatal("a stopped service was scaled up")
	}
}

func TestPausedReplicaOneIsATemplate(t *testing.T) {
	h := newHarness(t)
	h.daemon.Update("six-worker-research-1", func(c *dockertest.Container) { c.State = "paused" })
	h.setQueue("research", 10, 0)
	h.tick()
	h.tick()
	if got := h.replicas("worker-research"); !slices.Equal(got, []string{"six-worker-research-1", "six-worker-research-2"}) {
		t.Fatalf("replicas = %v", got)
	}
}

func TestNumbersFollowEveryExistingContainer(t *testing.T) {
	h := newHarness(t)
	h.add("worker-research", 3, func(c *dockertest.Container) { c.State = "exited" })
	h.setQueue("research", 10, 0)
	h.tick()
	h.tick()
	if got := h.replicas("worker-research"); !slices.Equal(got, []string{"six-worker-research-1", "six-worker-research-4"}) {
		t.Fatalf("replicas = %v", got)
	}
}

func TestDockerErrorsAreLoggedAndRetried(t *testing.T) {
	h := newHarness(t)
	h.setQueue("research", 10, 2)
	h.daemon.Fail("GET /containers/json", http.StatusInternalServerError, "daemon busy")
	h.tick()
	if got := h.logs.entries("list the containers of the project"); len(got) != 1 || !strings.Contains(got[0]["error"].(string), "daemon busy") {
		t.Fatalf("list error log = %v", got)
	}
	h.daemon.Fail("GET /containers/json", 0, "")
	h.daemon.Fail("POST /containers/create", http.StatusInternalServerError, "invalid environment POSTGRES_PASSWORD="+secret)
	h.tick()
	h.tick()
	failed := h.logs.entries("scale up failed")
	if len(failed) != 1 {
		t.Fatalf("failures = %v", failed)
	}
	if message := failed[0]["error"].(string); !strings.Contains(message, "POSTGRES_PASSWORD=[redacted]") {
		t.Fatalf("error = %q", message)
	}
	if strings.Contains(h.logs.String(), secret) {
		t.Fatal("the log contains an environment value of another container")
	}
	h.daemon.Fail("POST /containers/create", 0, "")
	h.tick()
	if got := h.replicas("worker-research"); len(got) != 2 {
		t.Fatalf("the scale-up was not retried: %v", got)
	}
	if got := h.daemon.Count("POST /containers/create"); got != 2 {
		t.Fatalf("create requests = %d, want 2", got)
	}
}

func TestReplicaThatDoesNotStartIsRemoved(t *testing.T) {
	h := newHarness(t)
	h.setQueue("research", 10, 2)
	h.daemon.Fail("POST /containers/{id}/start", http.StatusInternalServerError, "port is already allocated")
	h.tick()
	h.tick()
	if names := h.daemon.Names(); slices.Contains(names, "six-worker-research-2") {
		t.Fatalf("a replica that did not start was left behind: %v", names)
	}
	if failed := h.logs.entries("scale up failed"); len(failed) != 1 || !strings.Contains(failed[0]["error"].(string), "port is already allocated") {
		t.Fatalf("failures = %v", failed)
	}
}

func TestMovedImageReferenceKeepsReplicaOnesImage(t *testing.T) {
	h := newHarness(t)
	newer := "sha256:" + strings.Repeat("b", 64)
	h.daemon.SetImage(apiImage, newer)
	h.setQueue("research", 10, 2)
	h.tick()
	h.tick()
	clone := h.daemon.Get("six-worker-research-2")
	if clone == nil || clone.ImageRef != apiImageID || clone.ImageID != apiImageID {
		t.Fatalf("clone = %+v", clone)
	}
	if got := h.logs.entries("the image reference of replica 1 points to another image now; the new replica uses replica 1's image"); len(got) != 1 {
		t.Fatalf("no warning about the moved image: %s", h.logs.String())
	}
}

func TestServiceIsSkippedWhileItScales(t *testing.T) {
	h := newHarness(t, func(cfg *Config) {
		cfg.Services = []policy.Service{{Name: "library", Signal: policy.CPU, Min: 1, Max: 1}}
	})
	h.add("library", 2, nil)
	release := make(chan struct{})
	stopping := make(chan struct{}, 1)
	h.daemon.SetStopHook(func(*dockertest.Container) {
		stopping <- struct{}{}
		<-release
	})
	h.scaler.tick(t.Context())
	waitFor(t, stopping)
	h.scaler.tick(t.Context())
	h.scaler.tick(t.Context())
	if got := h.daemon.Count("POST /containers/{id}/stop"); got != 1 {
		t.Fatalf("stop requests while one is in flight = %d", got)
	}
	if !strings.Contains(h.logs.String(), `"msg":"scaling in progress","service":"library"`) {
		t.Fatalf("no skip was logged: %s", h.logs.String())
	}
	close(release)
	h.scaler.actions.Wait()
	if got := h.replicas("library"); !slices.Equal(got, []string{"six-library-1"}) {
		t.Fatalf("replicas = %v", got)
	}
}

// waitFor waits for a signal on ch and fails the test after five seconds.
func waitFor(t *testing.T, ch <-chan struct{}) {
	t.Helper()
	select {
	case <-ch:
	case <-time.After(5 * time.Second):
		t.Fatal("timed out")
	}
}

func TestProjectDiscovery(t *testing.T) {
	h := newHarness(t)
	h.tick()
	if h.scaler.project != project {
		t.Fatalf("project = %q", h.scaler.project)
	}
	if got := h.logs.entries("found the Compose project"); len(got) != 1 || got[0]["container"] != "six-autoscaler-1" {
		t.Fatalf("discovery log = %v", got)
	}

	tests := map[string]func(*Config){
		"the hostname cannot be read":   func(cfg *Config) { cfg.Hostname = func() (string, error) { return "", errors.New("no hostname") } },
		"the container is not known":    func(cfg *Config) { cfg.Hostname = func() (string, error) { return "f00dfeedf00d", nil } },
		"the container is not Composed": func(cfg *Config) { cfg.Hostname = func() (string, error) { return "loner", nil } },
	}
	for name, configure := range tests {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, configure)
			h.daemon.Add(&dockertest.Container{Name: "loner"})
			h.setQueue("research", 10, 2)
			h.tick()
			h.tick()
			if h.scaler.project != "" || len(h.logs.entries("decision")) != 0 {
				t.Fatalf("decided without a project: %s", h.logs.String())
			}
		})
	}
}

func TestConfiguredProjectSkipsDiscovery(t *testing.T) {
	h := newHarness(t, func(cfg *Config) {
		cfg.Project = project
		cfg.Hostname = func() (string, error) { return "", errors.New("not used") }
	})
	h.tick()
	if len(h.decisions("library")) != 1 {
		t.Fatalf("no decision with a configured project: %s", h.logs.String())
	}
}

func TestQueueReadingFailures(t *testing.T) {
	t.Run("psql fails", func(t *testing.T) {
		h := newHarness(t)
		h.queueStatus = 1
		h.tick()
		warnings := h.logs.entries("read the job queue")
		if len(warnings) != 1 || warnings[0]["error"] != `psql exited with status 1: ERROR:  relation "background_jobs" does not exist` {
			t.Fatalf("warnings = %v", warnings)
		}
		if got := h.lastDecision("worker-research"); got["code"] != string(policy.NoSignal) {
			t.Fatalf("decision = %v", got)
		}
	})
	t.Run("the database is down", func(t *testing.T) {
		h := newHarness(t)
		h.daemon.Update("six-postgres-1", func(c *dockertest.Container) { c.State = "exited" })
		h.tick()
		if warnings := h.logs.entries("read the job queue"); len(warnings) != 1 || !strings.Contains(warnings[0]["error"].(string), "no running container") {
			t.Fatalf("warnings = %v", warnings)
		}
	})
	t.Run("no worker runs", func(t *testing.T) {
		h := newHarness(t)
		h.daemon.Update("six-worker-research-1", func(c *dockertest.Container) { c.State = "exited" })
		h.tick()
		if got := h.daemon.Count("POST /containers/{id}/exec"); got != 0 {
			t.Fatalf("queried the queue %d times without a worker", got)
		}
	})
}

func TestStatisticsFailuresAreLogged(t *testing.T) {
	h := newHarness(t)
	h.daemon.Fail("GET /containers/{id}/stats", http.StatusInternalServerError, "cgroup gone")
	h.tick()
	h.tick()
	if got := h.logs.entries("read container statistics"); len(got) != 2 {
		t.Fatalf("warnings = %d", len(got))
	}
	if got := h.lastDecision("library"); got["code"] != string(policy.NoSignal) {
		t.Fatalf("decision = %v", got)
	}
}

func TestDecisionsAreLoggedWhenTheyChange(t *testing.T) {
	h := newHarness(t, func(cfg *Config) {
		cfg.Services = []policy.Service{{Name: "worker-research", Signal: policy.Queue, Min: 1, Max: 4}}
	})
	h.scaler.log = slog.New(slog.NewJSONHandler(h.logs, &slog.HandlerOptions{Level: slog.LevelInfo}))
	h.setQueue("research", 1, 2)
	for range 3 {
		h.tick()
	}
	if got := len(h.decisions("worker-research")); got != 1 {
		t.Fatalf("three steady intervals logged %d decisions at info level", got)
	}
	h.setQueue("research", 10, 2)
	h.tick()
	h.tick()
	h.tick()
	codes := []string{}
	for _, entry := range h.decisions("worker-research") {
		codes = append(codes, entry["code"].(string))
	}
	want := []string{string(policy.Steady), string(policy.Rising), string(policy.Overloaded), string(policy.Rising)}
	if !slices.Equal(codes, want) {
		t.Fatalf("logged codes = %v, want %v", codes, want)
	}
}

func TestRunStopsWhenTheContextEnds(t *testing.T) {
	h := newHarness(t, func(cfg *Config) { cfg.Interval = 20 * time.Millisecond })
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() {
		h.scaler.Run(ctx)
		close(done)
	}()
	deadline := time.Now().Add(5 * time.Second)
	for h.daemon.Count("GET /containers/json") < 3 {
		if time.Now().After(deadline) {
			t.Fatal("the loop did not run three intervals")
		}
		time.Sleep(5 * time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not return after the context ended")
	}
	data, err := os.ReadFile(h.scaler.cfg.Heartbeat)
	if err != nil || !strings.HasPrefix(string(data), "2026-12-06T12:00:00Z") {
		t.Fatalf("heartbeat = %q, %v", data, err)
	}
}

func TestRunWaitsForActionsUpToTheShutdownTimeout(t *testing.T) {
	h := newHarness(t, func(cfg *Config) {
		cfg.Interval = time.Hour
		cfg.ShutdownTimeout = 100 * time.Millisecond
		cfg.Services = []policy.Service{{Name: "library", Signal: policy.CPU, Min: 1, Max: 1}}
	})
	h.add("library", 2, nil)
	release := make(chan struct{})
	stopping := make(chan struct{}, 1)
	h.daemon.SetStopHook(func(*dockertest.Container) {
		stopping <- struct{}{}
		<-release
	})
	defer close(release)
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() {
		h.scaler.Run(ctx)
		close(done)
	}()
	waitFor(t, stopping)
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run waited past the shutdown timeout")
	}
	warning := h.logs.entries("stopping while replicas are still being scaled; Docker finishes stopping a replica on its own and the next docker compose up removes it")
	if len(warning) != 1 || warning[0]["services"] != "library" {
		t.Fatalf("shutdown warning = %v", warning)
	}
}

func TestHeartbeatFailureIsLogged(t *testing.T) {
	h := newHarness(t, func(cfg *Config) { cfg.Heartbeat = t.TempDir() + "/missing/heartbeat" })
	h.scaler.beat()
	if got := h.logs.entries("write the heartbeat file"); len(got) != 1 {
		t.Fatalf("heartbeat errors = %v", got)
	}
	h.scaler.cfg.Heartbeat = ""
	h.scaler.beat()
}

func TestNewAppliesDefaults(t *testing.T) {
	s := New(Config{}, docker.New("/nonexistent.sock"))
	if s.log == nil || s.now == nil || s.hostname == nil {
		t.Fatalf("defaults missing: %+v", s)
	}
}

func TestNoActionStartsOnceShutdownBegins(t *testing.T) {
	h := newHarness(t, func(cfg *Config) {
		cfg.Services = []policy.Service{{Name: "library", Signal: policy.CPU, Min: 1, Max: 1}}
	})
	h.add("library", 2, nil)
	ctx, cancel := context.WithCancel(t.Context())
	h.daemon.OnRequest("GET /containers/{id}/stats", cancel)
	h.scaler.tick(ctx)
	h.scaler.actions.Wait()
	if got := h.daemon.Count("POST /containers/{id}/stop"); got != 0 {
		t.Fatalf("a replica was stopped after the shutdown began: %d stop requests", got)
	}
	if got := h.replicas("library"); len(got) != 2 {
		t.Fatalf("replicas = %v", got)
	}
}

func TestHeartbeatOnlyFollowsIntervalsThatSawTheProject(t *testing.T) {
	h := newHarness(t, func(cfg *Config) { cfg.Interval = 20 * time.Millisecond })
	h.daemon.Fail("GET /containers/json", http.StatusInternalServerError, "daemon busy")
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() {
		h.scaler.Run(ctx)
		close(done)
	}()
	defer func() {
		cancel()
		<-done
	}()
	waitUntil(t, func() bool { return h.daemon.Count("GET /containers/json") >= 3 })
	first := modified(t, h.scaler.cfg.Heartbeat)
	listed := h.daemon.Count("GET /containers/json")
	waitUntil(t, func() bool { return h.daemon.Count("GET /containers/json") >= listed+2 })
	if got := modified(t, h.scaler.cfg.Heartbeat); !got.Equal(first) {
		t.Fatalf("the heartbeat moved from %s to %s while the project could not be listed", first, got)
	}
	h.daemon.Fail("GET /containers/json", 0, "")
	waitUntil(t, func() bool { return !modified(t, h.scaler.cfg.Heartbeat).Equal(first) })
}

func waitUntil(t *testing.T, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !condition() {
		if time.Now().After(deadline) {
			t.Fatal("timed out")
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func modified(t *testing.T, path string) time.Time {
	t.Helper()
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	return info.ModTime()
}

func TestMemoryGuardFailsClosed(t *testing.T) {
	tests := map[string]struct {
		status int
		reason string
	}{
		"a container's memory cannot be read":     {http.StatusInternalServerError, "the host memory could not be read"},
		"the service's replicas report no memory": {http.StatusNotFound, "the memory of its replicas could not be read"},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t)
			h.daemon.Fail("GET /containers/{id}/stats", tt.status, "statistics failed")
			h.setQueue("research", 10, 2)
			h.tick()
			h.tick()
			got := h.lastDecision("worker-research")
			if got["code"] != string(policy.MemoryGuard) || !strings.Contains(got["reason"].(string), tt.reason) {
				t.Fatalf("decision = %v", got)
			}
			if h.daemon.Count("POST /containers/create") != 0 {
				t.Fatal("scaled up without knowing the memory")
			}
		})
	}
}

func TestLostCreateAnswerLeavesNoContainer(t *testing.T) {
	h := newHarness(t)
	h.setQueue("research", 10, 2)
	h.daemon.FailAfter("POST /containers/create", http.StatusInternalServerError, "context deadline exceeded")
	h.tick()
	h.tick()
	if slices.Contains(h.daemon.Names(), "six-worker-research-2") {
		t.Fatalf("the container of the lost answer is still there: %v", h.daemon.Names())
	}
	forced := 0
	for _, request := range h.daemon.Requests() {
		if request.Pattern == "DELETE /containers/{id}" && request.Query.Get("force") == "true" {
			forced++
		}
	}
	if forced != 1 {
		t.Fatalf("forced removals = %d, want 1", forced)
	}

	h = newHarness(t)
	h.setQueue("research", 10, 2)
	h.daemon.Fail("POST /containers/create", http.StatusConflict, "Conflict. The container name is already in use.")
	h.tick()
	h.tick()
	for _, request := range h.daemon.Requests() {
		if request.Path == "/containers/six-worker-research-2/json" {
			t.Fatal("a refused create was cleaned up as if it might have succeeded")
		}
	}
}

func TestCPUSampleSurvivesAFailedRead(t *testing.T) {
	h := newHarness(t)
	h.load(0.9, "six-library-1")
	h.tick()
	h.daemon.Fail("GET /containers/{id}/stats", http.StatusInternalServerError, "slow daemon")
	h.load(0.9, "six-library-1")
	h.tick()
	h.daemon.Fail("GET /containers/{id}/stats", 0, "")
	h.load(0.9, "six-library-1")
	h.tick()
	if got := h.lastDecision("library"); got["code"] != string(policy.Rising) || got["cpu_cores_per_replica"] != 0.9 {
		t.Fatalf("decision after a failed read = %v", got)
	}
}
