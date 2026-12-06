package scaler

import (
	"bytes"
	"context"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"sync"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
)

// The database the queue lives in. The official postgres image trusts local
// socket connections, so psql runs in the database container without a
// password; connecting and the query each get five seconds, so psql does not
// linger in the database container when the autoscaler stops waiting.
// statsParallelism bounds concurrent statistics requests.
const (
	databaseService  = "postgres"
	databaseName     = "sixsentences"
	databaseUser     = "sixsentences"
	databaseOSUser   = "postgres"
	statsParallelism = 4
)

var databaseEnv = []string{"PGCONNECT_TIMEOUT=5", "PGOPTIONS=-c statement_timeout=5000"}

// queueQuery counts, per lane, the jobs that are due and the jobs that run.
const queueQuery = "SELECT lane, " +
	"count(*) FILTER (WHERE status = 'queued' AND available_at <= now()), " +
	"count(*) FILTER (WHERE status = 'running') " +
	"FROM background_jobs WHERE status IN ('queued', 'running') GROUP BY lane"

// cpuSample is the cumulative CPU time of a container and of the host when
// it was read.
type cpuSample struct {
	container uint64
	system    uint64
	cpus      uint32
}

// cores returns the CPU cores a container used on average between two
// samples, and false when the samples do not allow it.
func cores(previous, current cpuSample) (float64, bool) {
	if current.cpus == 0 || current.container < previous.container || current.system <= previous.system {
		return 0, false
	}
	used := float64(current.container - previous.container)
	elapsed := float64(current.system - previous.system)
	return used / elapsed * float64(current.cpus), true
}

// laneDepth is the number of due and running jobs of one lane.
type laneDepth struct {
	queued  int
	running int
}

// measure reads the signal of every managed service: the CPU cores per
// replica of the CPU services since the previous interval, and the queue of
// the worker services.
func (s *Scaler) measure(ctx context.Context, groups map[string][]replica) map[string]policy.Reading {
	readings := make(map[string]policy.Reading, len(s.cfg.Services))
	var sampled []string
	needQueue := false
	for _, svc := range s.cfg.Services {
		active := activeReplicas(groups[svc.Name])
		switch svc.Signal {
		case policy.CPU:
			for _, r := range active {
				sampled = append(sampled, r.id)
			}
		case policy.Queue:
			needQueue = needQueue || len(active) > 0
		}
	}

	stats, failures := s.stats(ctx, sampled)
	for id, err := range failures {
		s.log.Warn("read container statistics", "container", id[:min(12, len(id))], "error", err.Error())
	}
	usage := make(map[string]float64, len(stats))
	for id, st := range stats {
		current := cpuSample{container: st.CPUStats.CPUUsage.TotalUsage, system: st.CPUStats.SystemUsage, cpus: st.CPUs()}
		if previous, ok := s.samples[id]; ok {
			if value, ok := cores(previous, current); ok {
				usage[id] = value
			}
		}
		s.samples[id] = current
	}
	for id := range s.samples {
		if !slices.Contains(sampled, id) {
			delete(s.samples, id)
		}
	}

	var depth map[string]laneDepth
	if needQueue {
		var err error
		if depth, err = s.queueDepth(ctx, groups); err != nil {
			s.log.Warn("read the job queue", "error", err.Error())
		}
	}

	for _, svc := range s.cfg.Services {
		switch svc.Signal {
		case policy.CPU:
			total, n := 0.0, 0
			for _, r := range activeReplicas(groups[svc.Name]) {
				if value, ok := usage[r.id]; ok {
					total += value
					n++
				}
			}
			if n > 0 {
				readings[svc.Name] = policy.Reading{OK: true, CPU: total / float64(n)}
			}
		case policy.Queue:
			if depth == nil {
				continue
			}
			reading := policy.Reading{OK: true}
			for _, lane := range s.cfg.Lanes[svc.Name] {
				reading.Queued += depth[lane].queued
				reading.Running += depth[lane].running
			}
			readings[svc.Name] = reading
		}
	}
	return readings
}

// stats reads one sample of each container, a few at a time, and returns
// the samples and the errors of the containers whose sample failed. A
// container keeps its previous CPU sample when a read fails, so a slow
// daemon does not start the streaks over.
func (s *Scaler) stats(ctx context.Context, ids []string) (map[string]docker.Stats, map[string]error) {
	results := make(map[string]docker.Stats, len(ids))
	failures := map[string]error{}
	var mu sync.Mutex
	var wg sync.WaitGroup
	slots := make(chan struct{}, statsParallelism)
	for _, id := range ids {
		wg.Go(func() {
			slots <- struct{}{}
			defer func() { <-slots }()
			stats, err := s.docker.ContainerStats(ctx, id)
			mu.Lock()
			defer mu.Unlock()
			if err != nil {
				failures[id] = err
				return
			}
			results[id] = stats
		})
	}
	wg.Wait()
	return results, failures
}

// queueDepth counts the due and running jobs per lane with psql in the
// project's database container.
func (s *Scaler) queueDepth(ctx context.Context, groups map[string][]replica) (map[string]laneDepth, error) {
	var database *replica
	for _, r := range groups[databaseService] {
		if r.state == "running" && !r.oneOff {
			database = &r
			break
		}
	}
	if database == nil {
		return nil, fmt.Errorf("the %s service has no running container", databaseService)
	}
	cmd := []string{"psql", "-X", "-w", "-At", "-v", "ON_ERROR_STOP=1",
		"-U", databaseUser, "-d", databaseName, "-c", queueQuery}
	result, err := s.docker.Exec(ctx, database.id, docker.ExecConfig{Cmd: cmd, User: databaseOSUser, Env: databaseEnv})
	if err != nil {
		return nil, err
	}
	if result.ExitCode != 0 {
		message, _, _ := strings.Cut(string(bytes.TrimSpace(result.Stderr)), "\n")
		return nil, fmt.Errorf("psql exited with status %d: %s", result.ExitCode, message)
	}
	return parseDepth(result.Stdout)
}

// parseDepth reads the unaligned output of queueQuery: one "lane|queued|running"
// line per lane with jobs.
func parseDepth(output []byte) (map[string]laneDepth, error) {
	depth := map[string]laneDepth{}
	for line := range strings.Lines(string(output)) {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		fields := strings.Split(line, "|")
		if len(fields) != 3 {
			return nil, fmt.Errorf("unexpected psql output line %q", line)
		}
		queued, queuedErr := strconv.Atoi(fields[1])
		running, runningErr := strconv.Atoi(fields[2])
		if queuedErr != nil || runningErr != nil || queued < 0 || running < 0 {
			return nil, fmt.Errorf("unexpected psql output line %q", line)
		}
		current := depth[fields[0]]
		depth[fields[0]] = laneDepth{queued: current.queued + queued, running: current.running + running}
	}
	return depth, nil
}

// memoryProbe measures the host's memory once per interval, when the first
// scale-up asks for it, and accounts for the replicas added since.
type memoryProbe struct {
	measured bool
	err      error
	total    uint64
	used     uint64
	byID     map[string]uint64
	reserved uint64
}

// guard applies the memory guard to a scale-up of a service whose replicas
// are replicas. It fails closed: a host whose memory cannot be read, or a
// service none of whose replicas reports its memory, gets no new replica.
func (s *Scaler) guard(ctx context.Context, d policy.Decision, replicas []replica, probe *memoryProbe) policy.Decision {
	if !probe.measured {
		probe.measured = true
		probe.total, probe.used, probe.byID, probe.err = s.hostMemory(ctx)
		if probe.err != nil {
			s.log.Error("read the host memory", "error", probe.err.Error())
		}
	}
	refuse := func(why string) policy.Decision {
		return policy.Decision{Action: policy.Hold, Code: policy.MemoryGuard, Current: d.Current, Desired: d.Current,
			Reason: d.Reason + "; " + why}
	}
	if probe.err != nil {
		return refuse("the host memory could not be read")
	}
	var sum uint64
	n := 0
	for _, r := range activeReplicas(replicas) {
		if used, ok := probe.byID[r.id]; ok {
			sum += used
			n++
		}
	}
	if n == 0 {
		return refuse("the memory of its replicas could not be read")
	}
	memory := policy.Memory{Total: probe.total, Used: probe.used + probe.reserved, Replica: sum / uint64(n)}
	guarded := policy.GuardMemory(d, memory, s.cfg.MemoryReserve)
	if guarded.Action == policy.Up {
		probe.reserved += memory.Replica
	}
	return guarded
}

// hostMemory returns the host's total memory, the memory its running
// containers use and each container's share. A container that disappeared
// since the list uses no memory; any other failed sample is an error, since
// the sum would be too low.
func (s *Scaler) hostMemory(ctx context.Context) (uint64, uint64, map[string]uint64, error) {
	info, err := s.docker.Info(ctx)
	if err != nil {
		return 0, 0, nil, err
	}
	if info.MemTotal == 0 {
		return 0, 0, nil, fmt.Errorf("the daemon reports no total memory")
	}
	containers, err := s.docker.ListContainers(ctx, false)
	if err != nil {
		return 0, 0, nil, err
	}
	ids := make([]string, 0, len(containers))
	for _, container := range containers {
		ids = append(ids, container.ID)
	}
	samples, failures := s.stats(ctx, ids)
	for id, err := range failures {
		if !docker.IsNotFound(err) {
			return 0, 0, nil, fmt.Errorf("read the memory of container %s: %w", id[:min(12, len(id))], err)
		}
	}
	byID := map[string]uint64{}
	var used uint64
	for id, stats := range samples {
		byID[id] = stats.MemoryUsed()
		used += byID[id]
	}
	return info.MemTotal, used, byID, nil
}
