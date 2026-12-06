package scaler

import (
	"bytes"
	"encoding/json"
	"fmt"
	"log/slog"
	"maps"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/dockertest"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
)

const (
	project    = "six"
	interval   = 15 * time.Second
	apiImage   = "sixsentences-community-api:local"
	cpusOnHost = 4
	secret     = "4f9c2b7e1d8a6f3c5e0b9d2a7c4e1f8b"
)

var (
	apiImageID = "sha256:" + strings.Repeat("a", 64)
	testRules  = policy.Rules{
		CPUUp:        0.75,
		CPUDown:      0.2,
		Concurrency:  2,
		UpIntervals:  2,
		DownWindow:   5 * time.Minute,
		UpCooldown:   time.Minute,
		DownCooldown: 5 * time.Minute,
	}
)

// harness runs a Scaler against a fake daemon that holds a small Compose
// project, with a clock that advances one interval per tick.
type harness struct {
	t           *testing.T
	daemon      *dockertest.Server
	scaler      *Scaler
	logs        *syncBuffer
	queue       map[string][2]int
	queueStatus int
	queueMu     sync.Mutex
	clock       time.Time
}

type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

// entries returns the decoded log lines whose message is msg.
func (b *syncBuffer) entries(msg string) []map[string]any {
	var result []map[string]any
	for line := range strings.Lines(b.String()) {
		var entry map[string]any
		if json.Unmarshal([]byte(line), &entry) == nil && entry["msg"] == msg {
			result = append(result, entry)
		}
	}
	return result
}

func newHarness(t *testing.T, configure ...func(*Config)) *harness {
	t.Helper()
	h := &harness{
		t:      t,
		daemon: dockertest.New(t),
		logs:   &syncBuffer{},
		queue:  map[string][2]int{},
		clock:  time.Date(2026, 12, 6, 12, 0, 0, 0, time.UTC),
	}
	h.daemon.SetImage(apiImage, apiImageID)
	h.daemon.SetExec(func(_ *dockertest.Container, exec dockertest.Exec) (string, string, int) {
		h.queueMu.Lock()
		defer h.queueMu.Unlock()
		if h.queueStatus != 0 {
			return "", "ERROR:  relation \"background_jobs\" does not exist\nLINE 1: SELECT\n", h.queueStatus
		}
		if exec.User != "postgres" || exec.Cmd[0] != "psql" || !slices.Contains(exec.Cmd, queueQuery) ||
			!slices.Equal(exec.Env, []string{"PGCONNECT_TIMEOUT=5", "PGOPTIONS=-c statement_timeout=5000"}) {
			return "", "unexpected command", 127
		}
		var out strings.Builder
		for _, lane := range slices.Sorted(maps.Keys(h.queue)) {
			fmt.Fprintf(&out, "%s|%d|%d\n", lane, h.queue[lane][0], h.queue[lane][1])
		}
		return out.String(), "", 0
	})
	self := h.add("autoscaler", 1, nil)
	h.add("postgres", 1, nil)
	h.add("latex", 1, nil)
	h.add("studies", 1, nil)
	h.add("library", 1, nil)
	h.add("worker-research", 1, func(c *dockertest.Container) { c.Config["StopTimeout"] = 310 })
	cfg := Config{
		Services:        DefaultServices(),
		Rules:           testRules,
		Lanes:           WorkerLanes(),
		Interval:        interval,
		MemoryReserve:   1 << 30,
		Heartbeat:       t.TempDir() + "/heartbeat",
		ShutdownTimeout: 5 * time.Second,
		Logger:          slog.New(slog.NewJSONHandler(h.logs, &slog.HandlerOptions{Level: slog.LevelDebug})),
		Hostname:        func() (string, error) { return self.ID[:12], nil },
		Now:             func() time.Time { return h.clock },
	}
	for _, change := range configure {
		change(&cfg)
	}
	h.scaler = New(cfg, docker.New(h.daemon.Socket))
	t.Cleanup(func() {
		if t.Failed() {
			t.Logf("autoscaler log:\n%s", h.logs.String())
		}
	})
	return h
}

// add adds replica number of service, configured as Compose configures the
// project's containers.
func (h *harness) add(service string, number int, change func(*dockertest.Container)) *dockertest.Container {
	name := fmt.Sprintf("%s-%s-%d", project, service, number)
	container := &dockertest.Container{
		Name:     name,
		ImageRef: apiImage,
		ImageID:  apiImageID,
		Labels: map[string]string{
			labelProject:                     project,
			labelService:                     service,
			labelNumber:                      fmt.Sprint(number),
			labelOneOff:                      "False",
			labelReplace:                     "0123456789ab",
			"com.docker.compose.config-hash": "hash-of-" + service,
		},
		Config: map[string]any{
			"User":        "",
			"Env":         []string{"SIX_SERVICE=" + service, "POSTGRES_PASSWORD=" + secret, "SIX_WORKER=2"},
			"Cmd":         []string{"six-community-worker"},
			"Healthcheck": map[string]any{"Test": []string{"CMD", "true"}, "Interval": 15000000000},
			"StopSignal":  "SIGTERM",
		},
		HostConfig: map[string]any{
			"NetworkMode":    project + "_backend",
			"ReadonlyRootfs": true,
			"CapDrop":        []string{"ALL"},
			"SecurityOpt":    []string{"no-new-privileges:true"},
			"Init":           true,
			"Tmpfs":          map[string]string{"/tmp": "size=256m,mode=1777"},
			"Binds":          []string{project + "_app_data:/data:rw"},
			"RestartPolicy":  map[string]any{"Name": "unless-stopped", "MaximumRetryCount": 0},
			"LogConfig":      map[string]any{"Type": "json-file", "Config": map[string]string{"max-size": "10m"}},
			"Memory":         0,
		},
		Networks: map[string]dockertest.Endpoint{
			project + "_backend": {Aliases: []string{name, service}},
			project + "_egress":  {Aliases: []string{name, service}, GwPriority: 1},
		},
		OnlineCPUs:  cpusOnHost,
		SystemUsage: 1_000_000_000_000,
		MemoryUsage: 300 << 20,
	}
	if change != nil {
		change(container)
	}
	return h.daemon.Add(container)
}

// load makes every listed container use cores CPU cores over the next
// interval.
func (h *harness) load(cores float64, names ...string) {
	for _, name := range names {
		h.daemon.Update(name, func(c *dockertest.Container) {
			c.SystemUsage += uint64(interval.Nanoseconds()) * cpusOnHost
			c.CPUUsage += uint64(cores * float64(interval.Nanoseconds()))
		})
	}
}

func (h *harness) setQueue(lane string, queued, running int) {
	h.queueMu.Lock()
	defer h.queueMu.Unlock()
	h.queue[lane] = [2]int{queued, running}
}

// tick runs one interval, waits for the actions it started and advances the
// clock by one interval.
func (h *harness) tick() {
	h.t.Helper()
	h.scaler.tick(h.t.Context())
	h.scaler.actions.Wait()
	h.clock = h.clock.Add(interval)
}

// replicas returns the names of the running, paused or restarting
// containers of a service.
func (h *harness) replicas(service string) []string {
	var names []string
	for _, name := range h.daemon.Names() {
		if !strings.HasPrefix(name, project+"-"+service+"-") {
			continue
		}
		if c := h.daemon.Get(name); c != nil && c.State != "exited" && c.State != "created" {
			names = append(names, name)
		}
	}
	return names
}

// decisions returns the logged decisions for a service.
func (h *harness) decisions(service string) []map[string]any {
	var result []map[string]any
	for _, entry := range h.logs.entries("decision") {
		if entry["service"] == service {
			result = append(result, entry)
		}
	}
	return result
}

func (h *harness) lastDecision(service string) map[string]any {
	h.t.Helper()
	decisions := h.decisions(service)
	if len(decisions) == 0 {
		h.t.Fatalf("no decision was logged for %s", service)
	}
	return decisions[len(decisions)-1]
}
