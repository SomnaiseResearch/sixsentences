// Package policy decides how many replicas a service should run. Decide is a
// pure function of the service's bounds, the scaling rules, the state carried
// over from earlier intervals and one reading of the service's load, so every
// rule can be tested without Docker.
package policy

import (
	"fmt"
	"time"
)

// Signal names the load signal a service scales on.
type Signal string

// The signals: API services scale on CPU, workers on the depth of their
// job queue.
const (
	CPU   Signal = "cpu"
	Queue Signal = "queue"
)

// Service is a service the autoscaler manages and its replica bounds.
type Service struct {
	Name   string
	Signal Signal
	Min    int
	Max    int
}

// Rules are the thresholds, streaks and cooldowns shared by all services.
//
// A CPU service is overloaded above CPUUp cores per replica and underused
// below CPUDown. A queue service is overloaded when more jobs wait than its
// replicas run at once (Concurrency each) and underused when no job waits and
// the running jobs fit on one replica fewer. A service scales up after
// UpIntervals overloaded readings in a row and down after DownWindow of
// underused readings. Another scale-up waits UpCooldown after the last one,
// another scale-down DownCooldown after the last one.
type Rules struct {
	CPUUp        float64
	CPUDown      float64
	Concurrency  int
	UpIntervals  int
	DownWindow   time.Duration
	UpCooldown   time.Duration
	DownCooldown time.Duration
}

// Reading is one interval's measurement of a service's signal. OK is false
// when the signal could not be measured.
type Reading struct {
	OK      bool
	CPU     float64
	Queued  int
	Running int
}

// State is what Decide carries from one interval to the next: the current
// streak and the time of the last scaling in each direction.
type State struct {
	High     int
	LowSince time.Time
	LastUp   time.Time
	LastDown time.Time
}

// Scaled returns the state after the service was scaled in direction action
// at now. Both streaks start over.
func (s State) Scaled(action Action, now time.Time) State {
	next := State{LastUp: s.LastUp, LastDown: s.LastDown}
	switch action {
	case Up:
		next.LastUp = now
	case Down:
		next.LastDown = now
	}
	return next
}

// Action is what a decision does to the replica count.
type Action string

// The actions: keep the count, add one replica or remove one.
const (
	Hold Action = "hold"
	Up   Action = "up"
	Down Action = "down"
)

// Code classifies a decision. It changes only when the situation does, which
// makes it a good key for logging changes.
type Code string

// The decision codes.
const (
	NotRunning   Code = "not-running"
	NoSignal     Code = "no-signal"
	BelowMinimum Code = "below-minimum"
	AboveMaximum Code = "above-maximum"
	Steady       Code = "steady"
	Rising       Code = "rising"
	Overloaded   Code = "overloaded"
	AtMaximum    Code = "at-maximum"
	UpCooldown   Code = "up-cooldown"
	Falling      Code = "falling"
	Underused    Code = "underused"
	AtMinimum    Code = "at-minimum"
	DownCooldown Code = "down-cooldown"
	MemoryGuard  Code = "memory-guard"
)

// Decision is the outcome for one service in one interval.
type Decision struct {
	Action  Action
	Code    Code
	Current int
	Desired int
	Reason  string
}

type pressure int

const (
	normal pressure = iota
	high
	low
)

// Decide returns the decision for a service that runs replicas replicas and
// measured r at now, and the state for the next interval. It changes the
// replica count by at most one. A service without a running replica is left
// alone, so a service an operator stopped stays stopped.
func Decide(svc Service, rules Rules, st State, replicas int, r Reading, now time.Time) (Decision, State) {
	hold := Decision{Action: Hold, Current: replicas, Desired: replicas}
	if replicas < 1 {
		hold.Code, hold.Reason = NotRunning, "no replica is running; a stopped service is left alone"
		return hold, State{LastUp: st.LastUp, LastDown: st.LastDown}
	}
	if replicas < svc.Min {
		return bound(hold, Up, BelowMinimum, fmt.Sprintf("%s below the minimum of %d", count(replicas), svc.Min), st.LastUp, rules.UpCooldown, now), st
	}
	if replicas > svc.Max {
		return bound(hold, Down, AboveMaximum, fmt.Sprintf("%s above the maximum of %d", count(replicas), svc.Max), st.LastDown, rules.DownCooldown, now), st
	}
	if !r.OK {
		hold.Code, hold.Reason = NoSignal, "no reading of the "+string(svc.Signal)+" signal in this interval"
		return hold, State{LastUp: st.LastUp, LastDown: st.LastDown}
	}

	level, described := classify(svc.Signal, rules, replicas, r)
	next := st
	switch level {
	case high:
		next.High, next.LowSince = st.High+1, time.Time{}
	case low:
		next.High = 0
		if st.LowSince.IsZero() {
			next.LowSince = now
		}
	default:
		next.High, next.LowSince = 0, time.Time{}
	}

	switch {
	case level == high && next.High >= rules.UpIntervals:
		streak := fmt.Sprintf("%s for %s", described, intervals(next.High))
		switch {
		case replicas >= svc.Max:
			hold.Code, hold.Reason = AtMaximum, fmt.Sprintf("%s, but %d is the maximum", streak, svc.Max)
		case cooling(st.LastUp, rules.UpCooldown, now):
			hold.Code, hold.Reason = UpCooldown, fmt.Sprintf("%s; the last scale-up was %s ago, the cooldown is %s", streak, since(st.LastUp, now), rules.UpCooldown)
		default:
			return Decision{Action: Up, Code: Overloaded, Current: replicas, Desired: replicas + 1, Reason: streak}, next
		}
	case level == high:
		hold.Code, hold.Reason = Rising, fmt.Sprintf("%s for %d of %s", described, next.High, intervals(rules.UpIntervals))
	case level == low && now.Sub(next.LowSince) >= rules.DownWindow:
		streak := fmt.Sprintf("%s for %s", described, since(next.LowSince, now))
		switch {
		case replicas <= svc.Min:
			hold.Code, hold.Reason = AtMinimum, fmt.Sprintf("%s, but %d is the minimum", streak, svc.Min)
		case cooling(st.LastDown, rules.DownCooldown, now):
			hold.Code, hold.Reason = DownCooldown, fmt.Sprintf("%s; the last scale-down was %s ago, the cooldown is %s", streak, since(st.LastDown, now), rules.DownCooldown)
		default:
			return Decision{Action: Down, Code: Underused, Current: replicas, Desired: replicas - 1, Reason: streak}, next
		}
	case level == low:
		hold.Code, hold.Reason = Falling, fmt.Sprintf("%s for %s of %s", described, since(next.LowSince, now), rules.DownWindow)
	default:
		hold.Code, hold.Reason = Steady, described
	}
	return hold, next
}

// bound moves a service that is outside its bounds one step back, unless the
// cooldown of that direction is still running.
func bound(hold Decision, action Action, code Code, reason string, last time.Time, cooldown time.Duration, now time.Time) Decision {
	hold.Code = code
	if cooling(last, cooldown, now) {
		hold.Reason = fmt.Sprintf("%s; waiting %s for the cooldown", reason, last.Add(cooldown).Sub(now).Round(time.Second))
		return hold
	}
	desired := hold.Current + 1
	if action == Down {
		desired = hold.Current - 1
	}
	return Decision{Action: action, Code: code, Current: hold.Current, Desired: desired, Reason: reason}
}

// classify rates a reading and describes it.
func classify(signal Signal, rules Rules, replicas int, r Reading) (pressure, string) {
	if signal == Queue {
		capacity := replicas * rules.Concurrency
		switch {
		case r.Queued > capacity:
			return high, fmt.Sprintf("%s queued, more than %d per replica", jobs(r.Queued), rules.Concurrency)
		case r.Queued == 0 && r.Running <= (replicas-1)*rules.Concurrency:
			return low, fmt.Sprintf("no job queued and %d running, within the capacity of one replica fewer", r.Running)
		default:
			return normal, fmt.Sprintf("%s queued and %d running", jobs(r.Queued), r.Running)
		}
	}
	switch {
	case r.CPU > rules.CPUUp:
		return high, fmt.Sprintf("cpu %.2f cores per replica, above %.2f", r.CPU, rules.CPUUp)
	case r.CPU < rules.CPUDown:
		return low, fmt.Sprintf("cpu %.2f cores per replica, below %.2f", r.CPU, rules.CPUDown)
	default:
		return normal, fmt.Sprintf("cpu %.2f cores per replica, between %.2f and %.2f", r.CPU, rules.CPUDown, rules.CPUUp)
	}
}

func cooling(last time.Time, cooldown time.Duration, now time.Time) bool {
	return !last.IsZero() && now.Before(last.Add(cooldown))
}

func since(start, now time.Time) time.Duration {
	return now.Sub(start).Round(time.Second)
}

func count(replicas int) string {
	if replicas == 1 {
		return "1 replica is"
	}
	return fmt.Sprintf("%d replicas are", replicas)
}

func intervals(n int) string {
	if n == 1 {
		return "1 interval"
	}
	return fmt.Sprintf("%d intervals", n)
}

func jobs(n int) string {
	if n == 1 {
		return "1 job"
	}
	return fmt.Sprintf("%d jobs", n)
}

// Memory is the host's memory before a scale-up: the total the daemon
// reports, what its running containers use and what one more replica of the
// service is expected to use.
type Memory struct {
	Total   uint64
	Used    uint64
	Replica uint64
}

// Free returns the memory that would remain after one more replica.
func (m Memory) Free() uint64 {
	needed := m.Used + m.Replica
	if needed >= m.Total {
		return 0
	}
	return m.Total - needed
}

// GuardMemory turns a scale-up into a hold when less than reserve bytes would
// remain free afterwards. Other decisions pass unchanged.
func GuardMemory(d Decision, m Memory, reserve uint64) Decision {
	if d.Action != Up {
		return d
	}
	free := m.Free()
	if free >= reserve {
		return d
	}
	return Decision{
		Action:  Hold,
		Code:    MemoryGuard,
		Current: d.Current,
		Desired: d.Current,
		Reason: fmt.Sprintf("%s; another replica would leave %s of %s free, less than the %s reserve",
			d.Reason, FormatBytes(free), FormatBytes(m.Total), FormatBytes(reserve)),
	}
}

// FormatBytes renders a byte count in MiB, or in GiB from 1 GiB on.
func FormatBytes(n uint64) string {
	if n >= 1<<30 {
		return fmt.Sprintf("%.1f GiB", float64(n)/(1<<30))
	}
	return fmt.Sprintf("%d MiB", n>>20)
}
