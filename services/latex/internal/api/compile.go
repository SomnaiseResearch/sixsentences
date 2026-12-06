package api

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/latex/internal/engine"
)

// Error codes of request rejections; engine outcomes use engine.Outcome.
const (
	codeInvalidProject = "invalid_project"
	codeBusy           = "busy"
)

const warmupTimeout = 10 * time.Minute

// warmupDocument loads a few common packages so that the first user
// compilation finds the format file and the usual package files cached.
const warmupDocument = `\documentclass{article}
\usepackage[T1]{fontenc}
\usepackage{amsmath}
\usepackage{graphicx}
\usepackage{hyperref}
\begin{document}
Warm-up.
\end{document}
`

var (
	errCancelled = errors.New("cancelled by request")
	validID      = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
)

type compileFile struct {
	Path string `json:"path"`
	Data []byte `json:"data"`
}

type compileRequest struct {
	ID             string        `json:"id"`
	Files          []compileFile `json:"files"`
	TimeoutSeconds int           `json:"timeout_seconds"`
	Synctex        *bool         `json:"synctex"`
}

type compileResponse struct {
	OK         bool   `json:"ok"`
	PDF        []byte `json:"pdf"`
	Synctex    []byte `json:"synctex"`
	Log        string `json:"log"`
	ExitCode   *int   `json:"exit_code"`
	DurationMS int64  `json:"duration_ms"`
	Error      string `json:"error"`
}

type compileJob struct {
	id      string
	files   []engine.File
	bytes   int64
	options engine.CompileOptions
}

func (s *Server) handleCompile(w http.ResponseWriter, r *http.Request) {
	job, status, err := s.readJob(r)
	if err != nil {
		rejectCompile(w, status, codeInvalidProject, err.Error())
		return
	}
	ctx, cancel := context.WithCancelCause(r.Context())
	defer cancel(nil)
	if !s.running.add(job.id, cancel) {
		rejectCompile(w, http.StatusConflict, codeInvalidProject, "a compilation with this id is already running")
		return
	}
	defer s.running.remove(job.id)

	queued := time.Now()
	release, err := s.compiles.acquire(ctx)
	if errors.Is(err, errQueueTimeout) {
		s.logger.Warn("compile rejected", "id", job.id, "reason", "queue timeout")
		w.Header().Set("Retry-After", retryAfterSeconds)
		rejectCompile(w, http.StatusServiceUnavailable, codeBusy, "every compile slot is busy; retry later")
		return
	}
	if err != nil {
		s.logger.Info("compile cancelled while queued", "id", job.id)
		writeJSON(w, http.StatusOK, compileResponse{Error: string(engine.OutcomeCancelled)})
		return
	}
	defer release()
	s.runJob(ctx, w, job, time.Since(queued))
}

// readJob decodes and validates a compile request. On error the status is
// the HTTP status of the rejection.
func (s *Server) readJob(r *http.Request) (compileJob, int, error) {
	var request compileRequest
	if err := decodeJSON(r, &request); err != nil {
		return compileJob{}, decodeStatus(err), fmt.Errorf("invalid request: %w", err)
	}
	job, err := s.newJob(request)
	var invalid *engine.ProjectError
	if errors.As(err, &invalid) {
		return compileJob{}, http.StatusBadRequest, errors.New(invalid.Reason)
	}
	return job, http.StatusBadRequest, err
}

// runJob compiles a job that holds a compile slot and writes the outcome.
func (s *Server) runJob(ctx context.Context, w http.ResponseWriter, job compileJob, queueWait time.Duration) {
	result, err := s.engine.Compile(ctx, job.files, job.options)
	if err != nil {
		s.logger.Error("compile error", "id", job.id, "error", err)
		rejectCompile(w, http.StatusInternalServerError, string(engine.OutcomeFailed), "the service could not run the compilation")
		return
	}
	s.logger.Info("compile finished",
		"id", job.id,
		"files", len(job.files),
		"bytes", job.bytes,
		"outcome", outcomeName(result.Outcome),
		"exit_code", exitCodeValue(result.ExitCode),
		"queue_ms", queueWait.Milliseconds(),
		"duration_ms", result.Duration.Milliseconds(),
	)
	writeJSON(w, http.StatusOK, compileResponse{
		OK:         result.Outcome == engine.OutcomeOK,
		PDF:        result.PDF,
		Synctex:    result.Synctex,
		Log:        result.Log,
		ExitCode:   result.ExitCode,
		DurationMS: result.Duration.Milliseconds(),
		Error:      string(result.Outcome),
	})
}

func (s *Server) handleCancel(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if !s.running.cancel(id) {
		writeJSON(w, http.StatusNotFound, errorResponse{Error: "not_found", Message: "no queued or running compilation has this id"})
		return
	}
	s.logger.Info("compile cancel requested", "id", id)
	w.WriteHeader(http.StatusNoContent)
}

// newJob validates a decoded request and converts it into engine input.
func (s *Server) newJob(request compileRequest) (compileJob, error) {
	id := request.ID
	if id == "" {
		id = strings.ToLower(rand.Text())
	}
	if !validID.MatchString(id) {
		return compileJob{}, errors.New("id must be 1 to 128 letters, digits, dots, dashes or underscores")
	}
	seconds, maxSeconds := request.TimeoutSeconds, int(MaxCompileTimeout/time.Second)
	if seconds == 0 {
		seconds = int(DefaultCompileTimeout / time.Second)
	}
	if seconds < 1 || seconds > maxSeconds {
		return compileJob{}, fmt.Errorf("timeout_seconds must be between 1 and %d", maxSeconds)
	}
	files := make([]engine.File, len(request.Files))
	var total int64
	for i, file := range request.Files {
		files[i] = engine.File{Path: file.Path, Data: file.Data}
		total += int64(len(file.Data))
	}
	if err := engine.ValidateProject(files, s.limits); err != nil {
		return compileJob{}, err
	}
	synctex := request.Synctex == nil || *request.Synctex
	return compileJob{
		id:      id,
		files:   files,
		bytes:   total,
		options: engine.CompileOptions{Timeout: time.Duration(seconds) * time.Second, Synctex: synctex},
	}, nil
}

// Warmup compiles a small document once, so that the first user compilation
// does not download the Tectonic bundle. It holds a compile slot while it runs.
func (s *Server) Warmup(ctx context.Context) {
	release, err := s.compiles.wait(ctx)
	if err != nil {
		return
	}
	defer release()
	files := []engine.File{{Path: engine.EntryPoint, Data: []byte(warmupDocument)}}
	result, err := s.engine.Compile(ctx, files, engine.CompileOptions{Timeout: warmupTimeout})
	switch {
	case err != nil:
		s.logger.Warn("warm-up compile error", "error", err)
	case result.Outcome == engine.OutcomeOK:
		s.logger.Info("warm-up compile finished", "duration_ms", result.Duration.Milliseconds())
	default:
		s.logger.Log(ctx, warmupFailureLevel(result.Outcome), "warm-up compile did not succeed",
			"outcome", outcomeName(result.Outcome),
			"duration_ms", result.Duration.Milliseconds(),
			"log_tail", tail(result.Log, 600),
		)
	}
}

func warmupFailureLevel(outcome engine.Outcome) slog.Level {
	if outcome == engine.OutcomeCancelled {
		return slog.LevelInfo
	}
	return slog.LevelWarn
}

func rejectCompile(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, compileResponse{Error: code, Log: message})
}

func exitCodeValue(code *int) int {
	if code == nil {
		return -1
	}
	return *code
}

func outcomeName(outcome engine.Outcome) string {
	if outcome == engine.OutcomeOK {
		return "ok"
	}
	return string(outcome)
}

func tail(text string, size int) string {
	if len(text) <= size {
		return text
	}
	return text[len(text)-size:]
}
