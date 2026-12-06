package api

import (
	"context"
	"sync"
)

// registry tracks queued and running compilations by client id so that a
// DELETE request can cancel them.
type registry struct {
	mu   sync.Mutex
	jobs map[string]context.CancelCauseFunc
}

func newRegistry() *registry {
	return &registry{jobs: make(map[string]context.CancelCauseFunc)}
}

// add registers id and reports false when the id is already in use.
func (r *registry) add(id string, cancel context.CancelCauseFunc) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	if _, exists := r.jobs[id]; exists {
		return false
	}
	r.jobs[id] = cancel
	return true
}

func (r *registry) remove(id string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	delete(r.jobs, id)
}

// cancel stops the compilation registered under id and reports whether one
// was found.
func (r *registry) cancel(id string) bool {
	r.mu.Lock()
	cancel, found := r.jobs[id]
	r.mu.Unlock()
	if found {
		cancel(errCancelled)
	}
	return found
}
