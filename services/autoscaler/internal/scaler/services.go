package scaler

import "github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"

// DefaultServices returns the services the autoscaler manages, with their
// signal and default replica bounds. Every other service of the project,
// including the database, the gateway, the web client and the LaTeX service,
// is never touched.
func DefaultServices() []policy.Service {
	return []policy.Service{
		{Name: "identity", Signal: policy.CPU, Min: 1, Max: 2},
		{Name: "library", Signal: policy.CPU, Min: 1, Max: 4},
		{Name: "research", Signal: policy.CPU, Min: 1, Max: 4},
		{Name: "writing", Signal: policy.CPU, Min: 1, Max: 3},
		{Name: "datahub", Signal: policy.CPU, Min: 1, Max: 3},
		{Name: "platform", Signal: policy.CPU, Min: 1, Max: 2},
		{Name: "worker-chat", Signal: policy.Queue, Min: 1, Max: 3},
		{Name: "worker-research", Signal: policy.Queue, Min: 1, Max: 4},
		{Name: "worker-background", Signal: policy.Queue, Min: 1, Max: 3},
	}
}

// Excluded names the services that are never scaled, with the reason.
var Excluded = map[string]string{
	"studies": "it keeps the state of voice relay WebSockets in its process",
}

// WorkerLanes returns the job lanes each worker service serves. They follow
// SIX_JOBS_WORKER_LANE in compose.yaml and the lane table of
// services/api/src/sixsentences_server/jobs.py.
func WorkerLanes() map[string][]string {
	return map[string][]string{
		"worker-chat":       {"chat"},
		"worker-research":   {"research"},
		"worker-background": {"documents", "compile", "media", "notifications"},
	}
}
