package policy

import (
	"strings"
	"testing"
	"time"
)

var (
	start = time.Date(2026, 12, 6, 12, 0, 0, 0, time.UTC)
	rules = Rules{
		CPUUp:        0.75,
		CPUDown:      0.2,
		Concurrency:  2,
		UpIntervals:  2,
		DownWindow:   5 * time.Minute,
		UpCooldown:   time.Minute,
		DownCooldown: 5 * time.Minute,
	}
	api    = Service{Name: "library", Signal: CPU, Min: 1, Max: 4}
	worker = Service{Name: "worker-research", Signal: Queue, Min: 1, Max: 4}
)

func cpu(cores float64) Reading { return Reading{OK: true, CPU: cores} }

func queue(queued, running int) Reading { return Reading{OK: true, Queued: queued, Running: running} }

// step is one interval of a scenario: at start+at the service runs replicas
// replicas and measures reading; want and code are the expected decision.
type step struct {
	at       time.Duration
	replicas int
	reading  Reading
	want     Action
	code     Code
}

// play feeds the steps to Decide in order, carrying the state and recording
// every scaling as executed, as the control loop does.
func play(t *testing.T, svc Service, steps []step) State {
	t.Helper()
	var st State
	for i, s := range steps {
		now := start.Add(s.at)
		d, next := Decide(svc, rules, st, s.replicas, s.reading, now)
		if d.Action != s.want || d.Code != s.code {
			t.Fatalf("step %d at %s: decision %s/%s (%s), want %s/%s", i, s.at, d.Action, d.Code, d.Reason, s.want, s.code)
		}
		if d.Current != s.replicas {
			t.Fatalf("step %d: current %d, want %d", i, d.Current, s.replicas)
		}
		switch d.Action {
		case Up:
			if d.Desired != s.replicas+1 {
				t.Fatalf("step %d: desired %d after a scale-up from %d", i, d.Desired, s.replicas)
			}
			next = next.Scaled(Up, now)
		case Down:
			if d.Desired != s.replicas-1 {
				t.Fatalf("step %d: desired %d after a scale-down from %d", i, d.Desired, s.replicas)
			}
			next = next.Scaled(Down, now)
		default:
			if d.Desired != s.replicas {
				t.Fatalf("step %d: a hold changes the count from %d to %d", i, s.replicas, d.Desired)
			}
		}
		if d.Reason == "" {
			t.Fatalf("step %d: decision without a reason", i)
		}
		st = next
	}
	return st
}

func TestClassifyThresholds(t *testing.T) {
	tests := []struct {
		name     string
		signal   Signal
		replicas int
		reading  Reading
		want     pressure
	}{
		{"cpu above the up threshold", CPU, 2, cpu(0.76), high},
		{"cpu at the up threshold is not above it", CPU, 2, cpu(0.75), normal},
		{"cpu between the thresholds", CPU, 2, cpu(0.4), normal},
		{"cpu at the down threshold is not below it", CPU, 2, cpu(0.2), normal},
		{"cpu below the down threshold", CPU, 2, cpu(0.19), low},
		{"idle cpu", CPU, 1, cpu(0), low},
		{"more queued jobs than the replicas run at once", Queue, 2, queue(5, 4), high},
		{"as many queued jobs as the replicas run at once", Queue, 2, queue(4, 4), normal},
		{"one queued job on one replica", Queue, 1, queue(1, 2), normal},
		{"three queued jobs on one replica", Queue, 1, queue(3, 2), high},
		{"running jobs fit on one replica fewer", Queue, 2, queue(0, 2), low},
		{"running jobs need every replica", Queue, 2, queue(0, 3), normal},
		{"an idle single replica", Queue, 1, queue(0, 0), low},
		{"a busy single replica", Queue, 1, queue(0, 1), normal},
		{"a queued job blocks a scale-down", Queue, 3, queue(1, 0), normal},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, described := classify(tt.signal, rules, tt.replicas, tt.reading)
			if got != tt.want {
				t.Fatalf("classify = %d (%s), want %d", got, described, tt.want)
			}
			if described == "" {
				t.Fatal("classify gave no description")
			}
		})
	}
}

func TestDecideScalesUpAfterConsecutiveIntervals(t *testing.T) {
	tests := map[string]struct {
		svc   Service
		steps []step
	}{
		"cpu above the threshold twice in a row": {api, []step{
			{0, 1, cpu(0.9), Hold, Rising},
			{15 * time.Second, 1, cpu(0.8), Up, Overloaded},
		}},
		"a normal interval restarts the streak": {api, []step{
			{0, 1, cpu(0.9), Hold, Rising},
			{15 * time.Second, 1, cpu(0.5), Hold, Steady},
			{30 * time.Second, 1, cpu(0.9), Hold, Rising},
			{45 * time.Second, 1, cpu(0.9), Up, Overloaded},
		}},
		"an underused interval restarts the streak": {api, []step{
			{0, 2, cpu(0.9), Hold, Rising},
			{15 * time.Second, 2, cpu(0.1), Hold, Falling},
			{30 * time.Second, 2, cpu(0.9), Hold, Rising},
		}},
		"an interval without a reading restarts the streak": {api, []step{
			{0, 1, cpu(0.9), Hold, Rising},
			{15 * time.Second, 1, Reading{}, Hold, NoSignal},
			{30 * time.Second, 1, cpu(0.9), Hold, Rising},
			{45 * time.Second, 1, cpu(0.9), Up, Overloaded},
		}},
		"a queue backlog twice in a row": {worker, []step{
			{0, 1, queue(10, 2), Hold, Rising},
			{15 * time.Second, 1, queue(9, 2), Up, Overloaded},
		}},
		"a backlog that the replicas absorb": {worker, []step{
			{0, 2, queue(5, 4), Hold, Rising},
			{15 * time.Second, 2, queue(4, 4), Hold, Steady},
		}},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) { play(t, tt.svc, tt.steps) })
	}
}

func TestDecideScalesDownAfterTheWindow(t *testing.T) {
	tests := map[string]struct {
		svc   Service
		steps []step
	}{
		"cpu below the threshold for the whole window": {api, []step{
			{0, 2, cpu(0.1), Hold, Falling},
			{2 * time.Minute, 2, cpu(0.05), Hold, Falling},
			{5*time.Minute - time.Second, 2, cpu(0.1), Hold, Falling},
			{5 * time.Minute, 2, cpu(0.1), Down, Underused},
		}},
		"a normal interval restarts the window": {api, []step{
			{0, 2, cpu(0.1), Hold, Falling},
			{4 * time.Minute, 2, cpu(0.3), Hold, Steady},
			{4*time.Minute + 15*time.Second, 2, cpu(0.1), Hold, Falling},
			{5 * time.Minute, 2, cpu(0.1), Hold, Falling},
			{9*time.Minute + 15*time.Second, 2, cpu(0.1), Down, Underused},
		}},
		"an overloaded interval restarts the window": {api, []step{
			{0, 2, cpu(0.1), Hold, Falling},
			{4 * time.Minute, 2, cpu(0.9), Hold, Rising},
			{5 * time.Minute, 2, cpu(0.1), Hold, Falling},
		}},
		"an interval without a reading restarts the window": {api, []step{
			{0, 2, cpu(0.1), Hold, Falling},
			{4 * time.Minute, 2, Reading{}, Hold, NoSignal},
			{5 * time.Minute, 2, cpu(0.1), Hold, Falling},
		}},
		"an idle queue for the whole window": {worker, []step{
			{0, 3, queue(0, 4), Hold, Falling},
			{5 * time.Minute, 3, queue(0, 3), Down, Underused},
		}},
		"jobs that need every replica keep them": {worker, []step{
			{0, 3, queue(0, 4), Hold, Falling},
			{time.Minute, 3, queue(0, 5), Hold, Steady},
			{6 * time.Minute, 3, queue(0, 4), Hold, Falling},
		}},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) { play(t, tt.svc, tt.steps) })
	}
}

func TestDecideCooldowns(t *testing.T) {
	tests := map[string]struct {
		svc   Service
		steps []step
	}{
		"a second scale-up waits for the scale-up cooldown": {api, []step{
			{0, 1, cpu(0.9), Hold, Rising},
			{15 * time.Second, 1, cpu(0.9), Up, Overloaded},
			{30 * time.Second, 2, cpu(0.9), Hold, Rising},
			{45 * time.Second, 2, cpu(0.9), Hold, UpCooldown},
			{75*time.Second - time.Millisecond, 2, cpu(0.9), Hold, UpCooldown},
			{75 * time.Second, 2, cpu(0.9), Up, Overloaded},
		}},
		"a second scale-down waits for the scale-down cooldown": {api, []step{
			{0, 3, cpu(0.1), Hold, Falling},
			{5 * time.Minute, 3, cpu(0.1), Down, Underused},
			{5*time.Minute + 15*time.Second, 2, cpu(0.1), Hold, Falling},
			{9 * time.Minute, 2, cpu(0.1), Hold, Falling},
			{10*time.Minute + 15*time.Second, 2, cpu(0.1), Down, Underused},
		}},
		"a scale-up does not wait for the scale-down cooldown": {api, []step{
			{0, 3, cpu(0.1), Hold, Falling},
			{5 * time.Minute, 3, cpu(0.1), Down, Underused},
			{5*time.Minute + 15*time.Second, 2, cpu(0.9), Hold, Rising},
			{5*time.Minute + 30*time.Second, 2, cpu(0.9), Up, Overloaded},
		}},
		"a scale-down after a scale-up needs a full window": {api, []step{
			{0, 1, cpu(0.9), Hold, Rising},
			{15 * time.Second, 1, cpu(0.9), Up, Overloaded},
			{30 * time.Second, 2, cpu(0.1), Hold, Falling},
			{5*time.Minute + 15*time.Second, 2, cpu(0.1), Hold, Falling},
			{5*time.Minute + 30*time.Second, 2, cpu(0.1), Down, Underused},
		}},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) { play(t, tt.svc, tt.steps) })
	}
}

func TestDecideShortWindowWaitsForTheScaleDownCooldown(t *testing.T) {
	short := rules
	short.DownWindow = time.Minute
	st := State{}.Scaled(Down, start)
	d, st := Decide(api, short, st, 3, cpu(0.1), start.Add(15*time.Second))
	if d.Code != Falling {
		t.Fatalf("first reading = %s", d.Code)
	}
	d, _ = Decide(api, short, st, 3, cpu(0.1), start.Add(90*time.Second))
	if d.Action != Hold || d.Code != DownCooldown {
		t.Fatalf("decision inside the cooldown = %s/%s (%s)", d.Action, d.Code, d.Reason)
	}
	if !strings.Contains(d.Reason, "cooldown is 5m0s") {
		t.Fatalf("reason %q does not name the cooldown", d.Reason)
	}
}

func TestDecideBounds(t *testing.T) {
	small := Service{Name: "identity", Signal: CPU, Min: 1, Max: 2}
	pinned := Service{Name: "platform", Signal: CPU, Min: 2, Max: 3}
	tests := map[string]struct {
		svc   Service
		steps []step
	}{
		"overloaded at the maximum": {small, []step{
			{0, 2, cpu(0.9), Hold, Rising},
			{15 * time.Second, 2, cpu(0.9), Hold, AtMaximum},
			{30 * time.Second, 2, cpu(0.9), Hold, AtMaximum},
		}},
		"underused at the minimum": {small, []step{
			{0, 1, cpu(0), Hold, Falling},
			{5 * time.Minute, 1, cpu(0), Hold, AtMinimum},
		}},
		"below the minimum without a reading": {pinned, []step{
			{0, 1, Reading{}, Up, BelowMinimum},
		}},
		"below the minimum waits for the scale-up cooldown": {pinned, []step{
			{0, 1, Reading{}, Up, BelowMinimum},
			{15 * time.Second, 1, Reading{}, Hold, BelowMinimum},
			{time.Minute, 1, cpu(0.1), Up, BelowMinimum},
		}},
		"above the maximum, one step per cooldown": {small, []step{
			{0, 4, cpu(0.9), Down, AboveMaximum},
			{15 * time.Second, 3, cpu(0.9), Hold, AboveMaximum},
			{5 * time.Minute, 3, cpu(0.9), Down, AboveMaximum},
			{5*time.Minute + 15*time.Second, 2, cpu(0.9), Hold, Rising},
		}},
		"a service without a running replica is left alone": {api, []step{
			{0, 0, cpu(0.9), Hold, NotRunning},
			{15 * time.Second, 0, cpu(0.9), Hold, NotRunning},
			{30 * time.Second, 0, Reading{}, Hold, NotRunning},
		}},
		"a stopped service does not keep its streak": {api, []step{
			{0, 1, cpu(0.9), Hold, Rising},
			{15 * time.Second, 0, cpu(0.9), Hold, NotRunning},
			{30 * time.Second, 1, cpu(0.9), Hold, Rising},
		}},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) { play(t, tt.svc, tt.steps) })
	}
}

func TestDecideNeverLeavesTheBounds(t *testing.T) {
	readings := []Reading{cpu(0), cpu(0.1), cpu(0.5), cpu(0.9), cpu(4), {}}
	for _, svc := range []Service{api, {Name: "identity", Signal: CPU, Min: 1, Max: 2}, {Name: "x", Signal: CPU, Min: 2, Max: 2}} {
		for replicas := 0; replicas <= svc.Max+2; replicas++ {
			for _, reading := range readings {
				st := State{High: 5, LowSince: start.Add(-time.Hour)}
				d, _ := Decide(svc, rules, st, replicas, reading, start)
				if d.Desired-d.Current > 1 || d.Current-d.Desired > 1 {
					t.Fatalf("%s at %d replicas: %d to %d is more than one step", svc.Name, replicas, d.Current, d.Desired)
				}
				if replicas >= svc.Min && replicas <= svc.Max && (d.Desired < svc.Min || d.Desired > svc.Max) {
					t.Fatalf("%s at %d replicas: desired %d leaves [%d, %d]", svc.Name, replicas, d.Desired, svc.Min, svc.Max)
				}
				if replicas == 0 && d.Action != Hold {
					t.Fatalf("%s: a stopped service was scaled %s", svc.Name, d.Action)
				}
			}
		}
	}
}

func TestDecideReasons(t *testing.T) {
	tests := []struct {
		name     string
		svc      Service
		st       State
		replicas int
		reading  Reading
		want     []string
	}{
		{"overloaded cpu", api, State{High: 1}, 1, cpu(0.82), []string{"cpu 0.82 cores per replica, above 0.75", "for 2 intervals"}},
		{"rising cpu", api, State{}, 1, cpu(0.82), []string{"for 1 of 2 intervals"}},
		{"queue backlog", worker, State{High: 1}, 2, queue(12, 4), []string{"12 jobs queued, more than 2 per replica", "for 2 intervals"}},
		{"idle queue", worker, State{LowSince: start.Add(-5 * time.Minute)}, 2, queue(0, 1), []string{"no job queued and 1 running", "for 5m0s"}},
		{"falling cpu", api, State{LowSince: start.Add(-45 * time.Second)}, 2, cpu(0.1), []string{"below 0.20", "for 45s of 5m0s"}},
		{"cooling down after a scale-up", api, State{High: 3, LastUp: start.Add(-20 * time.Second)}, 2, cpu(0.9), []string{"the last scale-up was 20s ago, the cooldown is 1m0s"}},
		{"at the maximum", Service{Name: "identity", Signal: CPU, Min: 1, Max: 2}, State{High: 3}, 2, cpu(0.9), []string{"but 2 is the maximum"}},
		{"below the minimum", Service{Name: "platform", Signal: CPU, Min: 3, Max: 4}, State{}, 2, cpu(0.1), []string{"2 replicas are below the minimum of 3"}},
		{"above the maximum while cooling", Service{Name: "identity", Signal: CPU, Min: 1, Max: 2}, State{LastDown: start.Add(-time.Minute)}, 3, cpu(0.1), []string{"3 replicas are above the maximum of 2", "waiting 4m0s for the cooldown"}},
		{"no signal", worker, State{}, 1, Reading{}, []string{"no reading of the queue signal"}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			d, _ := Decide(tt.svc, rules, tt.st, tt.replicas, tt.reading, start)
			for _, part := range tt.want {
				if !strings.Contains(d.Reason, part) {
					t.Fatalf("reason %q does not contain %q", d.Reason, part)
				}
			}
		})
	}
}

func TestScaledStartsBothStreaksOver(t *testing.T) {
	st := State{High: 4, LowSince: start, LastUp: start.Add(-time.Hour), LastDown: start.Add(-2 * time.Hour)}
	up := st.Scaled(Up, start)
	if up.High != 0 || !up.LowSince.IsZero() || !up.LastUp.Equal(start) || !up.LastDown.Equal(st.LastDown) {
		t.Fatalf("after a scale-up: %+v", up)
	}
	down := st.Scaled(Down, start)
	if down.High != 0 || !down.LowSince.IsZero() || !down.LastDown.Equal(start) || !down.LastUp.Equal(st.LastUp) {
		t.Fatalf("after a scale-down: %+v", down)
	}
	held := st.Scaled(Hold, start)
	if held.High != 0 || !held.LastUp.Equal(st.LastUp) || !held.LastDown.Equal(st.LastDown) {
		t.Fatalf("after a hold: %+v", held)
	}
}

func TestGuardMemory(t *testing.T) {
	const gib = 1 << 30
	up := Decision{Action: Up, Code: Overloaded, Current: 2, Desired: 3, Reason: "cpu 0.90 cores per replica, above 0.75 for 2 intervals"}
	tests := []struct {
		name     string
		decision Decision
		memory   Memory
		reserve  uint64
		want     Code
	}{
		{"plenty of memory", up, Memory{Total: 16 * gib, Used: 4 * gib, Replica: gib / 2}, gib, Overloaded},
		{"exactly the reserve remains", up, Memory{Total: 8 * gib, Used: 6 * gib, Replica: gib}, gib, Overloaded},
		{"one byte short of the reserve", up, Memory{Total: 8 * gib, Used: 6*gib + 1, Replica: gib}, gib, MemoryGuard},
		{"the replica alone exceeds the reserve", up, Memory{Total: 8 * gib, Used: 6 * gib, Replica: 3 * gib}, gib, MemoryGuard},
		{"more in use than the host has", up, Memory{Total: 8 * gib, Used: 9 * gib}, gib, MemoryGuard},
		{"a reserve above the host memory", up, Memory{Total: 8 * gib, Used: gib}, 1 << 40, MemoryGuard},
		{"a hold passes", Decision{Action: Hold, Code: Steady, Current: 2, Desired: 2}, Memory{Total: gib, Used: gib}, gib, Steady},
		{"a scale-down passes", Decision{Action: Down, Code: Underused, Current: 2, Desired: 1}, Memory{Total: gib, Used: gib}, gib, Underused},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got := GuardMemory(tt.decision, tt.memory, tt.reserve)
			if got.Code != tt.want {
				t.Fatalf("code = %s (%s), want %s", got.Code, got.Reason, tt.want)
			}
			if tt.want == MemoryGuard {
				if got.Action != Hold || got.Desired != got.Current {
					t.Fatalf("a refused scale-up = %+v", got)
				}
				if !strings.Contains(got.Reason, "reserve") || !strings.HasPrefix(got.Reason, up.Reason) {
					t.Fatalf("reason %q does not explain the refusal", got.Reason)
				}
			} else if got != tt.decision {
				t.Fatalf("decision changed to %+v", got)
			}
		})
	}
}

func TestFormatBytes(t *testing.T) {
	tests := map[uint64]string{
		0:                "0 MiB",
		512 << 20:        "512 MiB",
		1 << 30:          "1.0 GiB",
		7 << 30:          "7.0 GiB",
		8217448448:       "7.7 GiB",
		(1 << 30) - 1:    "1023 MiB",
		3<<30 + 512<<20:  "3.5 GiB",
		(1 << 40) + 1<<0: "1024.0 GiB",
	}
	for n, want := range tests {
		if got := FormatBytes(n); got != want {
			t.Errorf("FormatBytes(%d) = %q, want %q", n, got, want)
		}
	}
}
