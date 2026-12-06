package api

import (
	"context"
	"errors"
	"net/http"

	"github.com/SomnaiseResearch/sixsentences/services/latex/internal/engine"
)

type forwardRequest struct {
	PDF     []byte `json:"pdf"`
	Synctex []byte `json:"synctex"`
	Path    string `json:"path"`
	Line    int    `json:"line"`
	Column  int    `json:"column"`
}

type inverseRequest struct {
	PDF     []byte  `json:"pdf"`
	Synctex []byte  `json:"synctex"`
	Page    int     `json:"page"`
	X       float64 `json:"x"`
	Y       float64 `json:"y"`
}

type syncResponse struct {
	Result any `json:"result"`
}

func (s *Server) handleForward(w http.ResponseWriter, r *http.Request) {
	request := forwardRequest{Column: 1}
	if err := decodeJSON(r, &request); err != nil {
		writeJSON(w, decodeStatus(err), errorResponse{Error: "invalid_request", Message: err.Error()})
		return
	}
	doc := engine.Document{PDF: request.PDF, Synctex: request.Synctex}
	s.lookup(w, r, func(ctx context.Context) (any, error) {
		return s.engine.SynctexForward(ctx, doc, request.Path, request.Line, request.Column)
	})
}

func (s *Server) handleInverse(w http.ResponseWriter, r *http.Request) {
	var request inverseRequest
	if err := decodeJSON(r, &request); err != nil {
		writeJSON(w, decodeStatus(err), errorResponse{Error: "invalid_request", Message: err.Error()})
		return
	}
	doc := engine.Document{PDF: request.PDF, Synctex: request.Synctex}
	s.lookup(w, r, func(ctx context.Context) (any, error) {
		return s.engine.SynctexInverse(ctx, doc, request.Page, request.X, request.Y)
	})
}

// lookup runs one SyncTeX query under the lookup limiter and writes the
// result envelope, which carries null when the utility found no mapping.
func (s *Server) lookup(w http.ResponseWriter, r *http.Request, query func(context.Context) (any, error)) {
	release, err := s.lookups.acquire(r.Context())
	if errors.Is(err, errQueueTimeout) {
		w.Header().Set("Retry-After", retryAfterSeconds)
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: codeBusy, Message: "every SyncTeX slot is busy; retry later"})
		return
	}
	if err != nil {
		return
	}
	defer release()
	result, err := query(r.Context())
	var invalid *engine.ProjectError
	switch {
	case errors.Is(err, engine.ErrSynctexMissing):
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "synctex_missing", Message: err.Error()})
	case errors.As(err, &invalid):
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "invalid_request", Message: invalid.Reason})
	case err != nil:
		s.logger.Error("synctex lookup error", "route", r.Pattern, "error", err)
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "internal", Message: "the SyncTeX lookup failed"})
	default:
		writeJSON(w, http.StatusOK, syncResponse{Result: result})
	}
}
