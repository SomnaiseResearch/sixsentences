// Package api exposes the LaTeX engine over HTTP.
package api

import (
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/latex/internal/engine"
)

// Request limits shared by every endpoint. The body limit matches the API.
const (
	MaxBodyBytes          = 160 << 20
	DefaultCompileTimeout = 300 * time.Second
	MaxCompileTimeout     = 900 * time.Second
	retryAfterSeconds     = "5"
)

// Config configures a Server. MaxConcurrent bounds simultaneous compilations
// and, separately, simultaneous SyncTeX lookups; QueueTimeout bounds how long
// a request waits for a free slot. A zero MaxBodyBytes means MaxBodyBytes.
type Config struct {
	Engine        *engine.Engine
	Limits        engine.Limits
	MaxConcurrent int
	QueueTimeout  time.Duration
	MaxBodyBytes  int64
	Logger        *slog.Logger
}

// Server serves the compile, SyncTeX and health endpoints.
type Server struct {
	engine   *engine.Engine
	limits   engine.Limits
	maxBody  int64
	compiles *limiter
	lookups  *limiter
	running  *registry
	logger   *slog.Logger
}

// New returns a Server for cfg.
func New(cfg Config) *Server {
	logger := cfg.Logger
	if logger == nil {
		logger = slog.New(slog.DiscardHandler)
	}
	maxBody := cfg.MaxBodyBytes
	if maxBody <= 0 {
		maxBody = MaxBodyBytes
	}
	return &Server{
		engine:   cfg.Engine,
		limits:   cfg.Limits,
		maxBody:  maxBody,
		compiles: newLimiter(cfg.MaxConcurrent, cfg.QueueTimeout),
		lookups:  newLimiter(cfg.MaxConcurrent, cfg.QueueTimeout),
		running:  newRegistry(),
		logger:   logger,
	}
}

// Handler returns the HTTP routes of the service.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.handleHealth)
	mux.HandleFunc("GET /readyz", s.handleReady)
	mux.HandleFunc("POST /v1/compile", s.handleCompile)
	mux.HandleFunc("DELETE /v1/compile/{id}", s.handleCancel)
	mux.HandleFunc("POST /v1/synctex/forward", s.handleForward)
	mux.HandleFunc("POST /v1/synctex/inverse", s.handleInverse)
	return s.instrument(mux)
}

type errorResponse struct {
	Error   string `json:"error"`
	Message string `json:"message"`
}

func (s *Server) handleHealth(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

func (s *Server) handleReady(w http.ResponseWriter, _ *http.Request) {
	if err := s.engine.Ready(); err != nil {
		s.logger.Warn("not ready", "error", err)
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "not_ready", Message: err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "ready"})
}

// decodeJSON reads exactly one JSON object with known fields into dst.
func decodeJSON(r *http.Request, dst any) error {
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(dst); err != nil {
		return err
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		return errors.New("the body must contain exactly one JSON object")
	}
	return nil
}

// decodeStatus maps a decoding error to its HTTP status.
func decodeStatus(err error) int {
	var tooLarge *http.MaxBytesError
	if errors.As(err, &tooLarge) {
		return http.StatusRequestEntityTooLarge
	}
	return http.StatusBadRequest
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

// instrument bounds every request body and records one structured line per
// request: method, route pattern, status and duration. Bodies are never
// logged.
func (s *Server) instrument(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		r.Body = http.MaxBytesReader(w, r.Body, s.maxBody)
		recorder := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
		next.ServeHTTP(recorder, r)
		level := slog.LevelInfo
		if r.URL.Path == "/healthz" || r.URL.Path == "/readyz" {
			level = slog.LevelDebug
		}
		s.logger.Log(r.Context(), level, "request",
			"method", r.Method,
			"route", r.Pattern,
			"status", recorder.status,
			"duration_ms", time.Since(started).Milliseconds(),
		)
	})
}
