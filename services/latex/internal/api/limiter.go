package api

import (
	"context"
	"errors"
	"sync"
	"time"
)

var errQueueTimeout = errors.New("no free slot within the queue timeout")

// limiter bounds concurrent work and how long a request may wait for a slot.
type limiter struct {
	slots   chan struct{}
	timeout time.Duration
}

func newLimiter(capacity int, timeout time.Duration) *limiter {
	return &limiter{slots: make(chan struct{}, max(capacity, 1)), timeout: timeout}
}

// acquire blocks until a slot is free, ctx ends or the queue timeout elapses.
// A nil error comes with a release function that is safe to call twice.
func (l *limiter) acquire(ctx context.Context) (func(), error) {
	release := sync.OnceFunc(func() { <-l.slots })
	select {
	case l.slots <- struct{}{}:
		return release, nil
	default:
	}
	timer := time.NewTimer(l.timeout)
	defer timer.Stop()
	select {
	case l.slots <- struct{}{}:
		return release, nil
	case <-timer.C:
		return nil, errQueueTimeout
	case <-ctx.Done():
		return nil, context.Cause(ctx)
	}
}

// wait blocks until a slot is free or ctx ends, without a queue timeout.
func (l *limiter) wait(ctx context.Context) (func(), error) {
	select {
	case l.slots <- struct{}{}:
		return sync.OnceFunc(func() { <-l.slots }), nil
	case <-ctx.Done():
		return nil, context.Cause(ctx)
	}
}
