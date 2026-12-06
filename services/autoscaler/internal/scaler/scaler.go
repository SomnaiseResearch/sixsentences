// Package scaler runs the control loop of the autoscaler. Every interval it
// lists the containers of the Compose project it runs in, measures the load
// of each managed service, asks the policy for a decision and adds or removes
// one replica through the Docker Engine API.
package scaler

import (
	"context"
	"encoding/json"
	"log/slog"
	"maps"
	"math"
	"os"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
)

// Config configures a Scaler. Services are decided in their order; Lanes
// maps every queue service to the job lanes it serves. Project is found
// through the labels of the autoscaler's own container when empty, which
// Hostname names. The loop rewrites the Heartbeat file after every interval.
// On shutdown, Run waits up to ShutdownTimeout for scaling actions.
type Config struct {
	Services        []policy.Service
	Rules           policy.Rules
	Lanes           map[string][]string
	Interval        time.Duration
	MemoryReserve   uint64
	Project         string
	Heartbeat       string
	ShutdownTimeout time.Duration
	Logger          *slog.Logger
	Hostname        func() (string, error)
	Now             func() time.Time
}

// Scaler adds and removes replicas of the services of one Compose project.
type Scaler struct {
	cfg      Config
	docker   *docker.Client
	log      *slog.Logger
	now      func() time.Time
	hostname func() (string, error)

	project string
	samples map[string]cpuSample
	logged  map[string]policy.Code

	mu      sync.Mutex
	states  map[string]policy.State
	busy    map[string]bool
	actions sync.WaitGroup
}

// New returns a Scaler that talks to Docker through client.
func New(cfg Config, client *docker.Client) *Scaler {
	s := &Scaler{
		cfg:      cfg,
		docker:   client,
		log:      cfg.Logger,
		now:      cfg.Now,
		hostname: cfg.Hostname,
		project:  cfg.Project,
		samples:  map[string]cpuSample{},
		logged:   map[string]policy.Code{},
		states:   map[string]policy.State{},
		busy:     map[string]bool{},
	}
	if s.log == nil {
		s.log = slog.New(slog.DiscardHandler)
	}
	if s.now == nil {
		s.now = time.Now
	}
	if s.hostname == nil {
		s.hostname = os.Hostname
	}
	return s
}

// Run controls the replicas until ctx ends and then waits up to the shutdown
// timeout for scaling actions in progress. A failing interval is logged and
// the next one starts on schedule; nothing here stops the loop. The heartbeat
// is rewritten at the start and after every interval that could list the
// project's containers, so the health check also reports an autoscaler that
// cannot see Docker.
func (s *Scaler) Run(ctx context.Context) {
	s.beat()
	ticker := time.NewTicker(s.cfg.Interval)
	defer ticker.Stop()
	for {
		if s.tick(ctx) {
			s.beat()
		}
		select {
		case <-ctx.Done():
			s.drain()
			return
		case <-ticker.C:
		}
	}
}

// tick runs one interval: it observes the project, measures the signals,
// decides for every managed service and starts the scaling actions. Docker
// requests of an interval end with it, so the heartbeat is never more than
// two intervals old while the loop runs. It reports whether it could list the
// project's containers. Once ctx has ended it starts no more actions.
func (s *Scaler) tick(ctx context.Context) bool {
	parent := ctx
	ctx, cancel := context.WithTimeout(ctx, s.cfg.Interval)
	defer cancel()
	if !s.discover(ctx) {
		return false
	}
	containers, err := s.docker.ListContainers(ctx, true, labelProject+"="+s.project)
	if err != nil {
		s.log.Error("list the containers of the project", "project", s.project, "error", err.Error())
		return false
	}
	groups := groupReplicas(containers)
	readings := s.measure(ctx, groups)
	now := s.now()
	probe := &memoryProbe{}
	for _, svc := range s.cfg.Services {
		if parent.Err() != nil {
			return true
		}
		if s.isBusy(svc.Name) {
			s.log.Debug("scaling in progress", "service", svc.Name)
			continue
		}
		replicas := groups[svc.Name]
		reading := readings[svc.Name]
		s.mu.Lock()
		decision, next := policy.Decide(svc, s.cfg.Rules, s.states[svc.Name], len(activeReplicas(replicas)), reading, now)
		s.states[svc.Name] = next
		s.mu.Unlock()
		if decision.Action == policy.Up {
			decision = s.guard(ctx, decision, replicas, probe)
		}
		s.logDecision(ctx, svc, reading, decision)
		switch decision.Action {
		case policy.Up:
			s.launch(ctx, svc.Name, decision, func(ctx context.Context) (string, error) {
				return s.scaleUp(ctx, svc.Name, replicas)
			})
		case policy.Down:
			s.launch(ctx, svc.Name, decision, func(ctx context.Context) (string, error) {
				return s.scaleDown(ctx, svc.Name, replicas)
			})
		}
	}
	return true
}

// discover finds the Compose project from the labels of the autoscaler's
// own container, whose id is the hostname Docker gives it.
func (s *Scaler) discover(ctx context.Context) bool {
	if s.project != "" {
		return true
	}
	hostname, err := s.hostname()
	if err != nil {
		s.log.Error("read the hostname", "error", err.Error())
		return false
	}
	self, err := s.docker.InspectContainer(ctx, hostname)
	if err != nil {
		s.log.Error("find the autoscaler's own container to learn its Compose project", "hostname", hostname, "error", err.Error())
		return false
	}
	var config struct {
		Labels map[string]string `json:"Labels"`
	}
	if err := json.Unmarshal(self.Config, &config); err != nil || config.Labels[labelProject] == "" {
		s.log.Error("the autoscaler's container has no Compose project label; start it with docker compose", "container", strings.TrimPrefix(self.Name, "/"))
		return false
	}
	s.project = config.Labels[labelProject]
	s.log.Info("found the Compose project", "project", s.project, "container", strings.TrimPrefix(self.Name, "/"))
	return true
}

// logDecision writes a decision at info level when it scales or differs in
// kind from the service's previous decision, and at debug level otherwise.
func (s *Scaler) logDecision(ctx context.Context, svc policy.Service, r policy.Reading, d policy.Decision) {
	level := slog.LevelDebug
	if d.Action != policy.Hold || s.logged[svc.Name] != d.Code {
		level = slog.LevelInfo
		if d.Code == policy.MemoryGuard {
			level = slog.LevelWarn
		}
	}
	s.logged[svc.Name] = d.Code
	if !s.log.Enabled(ctx, level) {
		return
	}
	attrs := []slog.Attr{
		slog.String("service", svc.Name),
		slog.String("signal", string(svc.Signal)),
	}
	if r.OK && svc.Signal == policy.CPU {
		attrs = append(attrs, slog.Float64("cpu_cores_per_replica", math.Round(r.CPU*1000)/1000))
	}
	if r.OK && svc.Signal == policy.Queue {
		attrs = append(attrs, slog.Int("queued", r.Queued), slog.Int("running", r.Running))
	}
	attrs = append(attrs,
		slog.Int("current", d.Current),
		slog.Int("desired", d.Desired),
		slog.String("action", string(d.Action)),
		slog.String("code", string(d.Code)),
		slog.String("reason", d.Reason),
	)
	s.log.LogAttrs(ctx, level, "decision", attrs...)
}

// launch runs a scaling action in the background, so that a replica that
// drains for minutes does not hold up the other services. The service is
// skipped until the action ends; only a successful action starts its
// cooldown, so a failed one is retried in the next interval.
func (s *Scaler) launch(ctx context.Context, service string, d policy.Decision, act func(context.Context) (string, error)) {
	s.mu.Lock()
	s.busy[service] = true
	s.mu.Unlock()
	ctx = context.WithoutCancel(ctx)
	s.actions.Go(func() {
		started := time.Now()
		container, err := act(ctx)
		s.mu.Lock()
		delete(s.busy, service)
		if err == nil {
			s.states[service] = s.states[service].Scaled(d.Action, s.now())
		}
		s.mu.Unlock()
		if err != nil {
			s.log.Error("scale "+string(d.Action)+" failed", "service", service, "current", d.Current, "desired", d.Desired, "error", err.Error())
			return
		}
		s.log.Info("scaled "+string(d.Action), "service", service, "container", container,
			"replicas", d.Desired, "duration", time.Since(started).Round(time.Millisecond).String())
	})
}

func (s *Scaler) isBusy(service string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.busy[service]
}

// drain waits for the scaling actions in progress, up to the shutdown timeout.
func (s *Scaler) drain() {
	done := make(chan struct{})
	go func() {
		s.actions.Wait()
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(s.cfg.ShutdownTimeout):
		s.mu.Lock()
		services := slices.Sorted(maps.Keys(s.busy))
		s.mu.Unlock()
		s.log.Warn("stopping while replicas are still being scaled; Docker finishes stopping a replica on its own and the next docker compose up removes it",
			"services", strings.Join(services, ","))
	}
}

// beat rewrites the heartbeat file that the health check reads.
func (s *Scaler) beat() {
	if s.cfg.Heartbeat == "" {
		return
	}
	stamp := []byte(s.now().UTC().Format(time.RFC3339) + "\n")
	if err := os.WriteFile(s.cfg.Heartbeat, stamp, 0o644); err != nil {
		s.log.Error("write the heartbeat file", "path", s.cfg.Heartbeat, "error", err.Error())
	}
}
