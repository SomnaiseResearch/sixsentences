package api

import (
	"encoding/json"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
)

func TestSynctexEndpoints(t *testing.T) {
	document := map[string]any{"pdf": []byte("%PDF-1.4"), "synctex": []byte("sync")}
	with := func(extra map[string]any) map[string]any {
		body := map[string]any{}
		for key, value := range document {
			body[key] = value
		}
		for key, value := range extra {
			body[key] = value
		}
		return body
	}
	tests := []struct {
		name       string
		script     string
		missing    bool
		path       string
		body       any
		wantStatus int
		wantBody   string
	}{
		{
			name:       "forward finds a rectangle",
			script:     "test \"$3\" = 4:1:chapters/a.tex || exit 9\nprintf 'Page:3\\nx:10.5\\ny:20\\nW:30\\nH:5\\n'\n",
			path:       "/v1/synctex/forward",
			body:       with(map[string]any{"path": "chapters/a.tex", "line": 4}),
			wantStatus: http.StatusOK,
			wantBody:   `{"result":{"page":3,"x":10.5,"y":20,"width":30,"height":5}}`,
		},
		{
			name:       "forward without mapping",
			script:     "exit 1\n",
			path:       "/v1/synctex/forward",
			body:       with(map[string]any{"path": "main.tex", "line": 1, "column": 1}),
			wantStatus: http.StatusOK,
			wantBody:   `{"result":null}`,
		},
		{
			name:       "forward rejects traversal",
			script:     "exit 0\n",
			path:       "/v1/synctex/forward",
			body:       with(map[string]any{"path": "../etc/passwd", "line": 1}),
			wantStatus: http.StatusBadRequest,
			wantBody:   `"error":"invalid_request"`,
		},
		{
			name:       "inverse finds a source line",
			script:     "printf 'Input:%s/main.tex\\nLine:8\\nColumn:2\\n' \"$(pwd -P)\"\n",
			path:       "/v1/synctex/inverse",
			body:       with(map[string]any{"page": 1, "x": 72.0, "y": 700.5}),
			wantStatus: http.StatusOK,
			wantBody:   `{"result":{"path":"main.tex","line":8,"column":2}}`,
		},
		{
			name:       "inverse without mapping",
			script:     "exit 1\n",
			path:       "/v1/synctex/inverse",
			body:       with(map[string]any{"page": 1, "x": 1, "y": 1}),
			wantStatus: http.StatusOK,
			wantBody:   `{"result":null}`,
		},
		{
			name:       "missing utility",
			missing:    true,
			path:       "/v1/synctex/inverse",
			body:       with(map[string]any{"page": 1, "x": 1, "y": 1}),
			wantStatus: http.StatusServiceUnavailable,
			wantBody:   `"error":"synctex_missing"`,
		},
		{
			name:       "unknown field",
			script:     "exit 0\n",
			path:       "/v1/synctex/inverse",
			body:       with(map[string]any{"page": 1, "command": "rm"}),
			wantStatus: http.StatusBadRequest,
			wantBody:   `"error":"invalid_request"`,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			service := startService(t, "exit 0\n")
			service.engine.Synctex = filepath.Join(t.TempDir(), "synctex")
			if !tt.missing {
				service.engine.Synctex = writeScript(t, tt.script)
			}
			response, body := service.do(t, http.MethodPost, tt.path, tt.body)
			if response.StatusCode != tt.wantStatus {
				t.Fatalf("status = %d %s, want %d", response.StatusCode, body, tt.wantStatus)
			}
			if !json.Valid(body) || !strings.Contains(string(body), tt.wantBody) {
				t.Fatalf("body = %s, want it to contain %s", body, tt.wantBody)
			}
		})
	}
}
