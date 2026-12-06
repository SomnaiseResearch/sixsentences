package api

import (
	"bytes"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/latex/internal/engine"
)

const successScript = `printf '%%PDF-1.4 fake\n' > main.pdf
root="$(pwd -P)"
printf 'Input:1:%s/main.tex\n' "$root" | gzip -c > main.synctex.gz
echo "note: Writing main.pdf"
`

type testService struct {
	url    string
	server *Server
	engine *engine.Engine
	logs   *syncBuffer
}

type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func writeScript(t *testing.T, body string) string {
	t.Helper()
	name := filepath.Join(t.TempDir(), "fake-tool")
	if err := os.WriteFile(name, []byte("#!/bin/sh\n"+body), 0o755); err != nil {
		t.Fatal(err)
	}
	return name
}

func startService(t *testing.T, script string, configure ...func(*Config)) *testService {
	t.Helper()
	logs := &syncBuffer{}
	eng := &engine.Engine{
		Binary:    writeScript(t, script),
		Synctex:   writeScript(t, "exit 1\n"),
		CacheDir:  t.TempDir(),
		WorkDir:   t.TempDir(),
		KillGrace: 200 * time.Millisecond,
	}
	cfg := Config{
		Engine:        eng,
		Limits:        engine.DefaultLimits(),
		MaxConcurrent: 2,
		QueueTimeout:  2 * time.Second,
		MaxBodyBytes:  1 << 20,
		Logger:        slog.New(slog.NewJSONHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug})),
	}
	for _, change := range configure {
		change(&cfg)
	}
	server := New(cfg)
	httpServer := httptest.NewServer(server.Handler())
	t.Cleanup(httpServer.Close)
	return &testService{url: httpServer.URL, server: server, engine: eng, logs: logs}
}

func (s *testService) do(t *testing.T, method, path string, body any) (*http.Response, []byte) {
	t.Helper()
	var reader io.Reader
	switch value := body.(type) {
	case nil:
	case string:
		reader = strings.NewReader(value)
	default:
		encoded, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		reader = bytes.NewReader(encoded)
	}
	request, err := http.NewRequest(method, s.url+path, reader)
	if err != nil {
		t.Fatal(err)
	}
	request.Header.Set("Content-Type", "application/json")
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	data, err := io.ReadAll(response.Body)
	if err != nil {
		t.Fatal(err)
	}
	return response, data
}

func decode[T any](t *testing.T, data []byte) T {
	t.Helper()
	var value T
	if err := json.Unmarshal(data, &value); err != nil {
		t.Fatalf("decode %q: %v", data, err)
	}
	return value
}

func TestHealthz(t *testing.T) {
	service := startService(t, "exit 0\n")
	response, body := service.do(t, http.MethodGet, "/healthz", nil)
	if response.StatusCode != http.StatusOK || !strings.Contains(string(body), `"ok"`) {
		t.Fatalf("GET /healthz = %d %s", response.StatusCode, body)
	}
}

func TestReadyz(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(t *testing.T, e *engine.Engine)
		status int
	}{
		{"ready", func(*testing.T, *engine.Engine) {}, http.StatusOK},
		{"engine missing", func(t *testing.T, e *engine.Engine) {
			e.Binary = filepath.Join(t.TempDir(), "tectonic")
		}, http.StatusServiceUnavailable},
		{"cache not writable", func(t *testing.T, e *engine.Engine) {
			e.CacheDir = filepath.Join(t.TempDir(), "file")
			if err := os.WriteFile(e.CacheDir, nil, 0o600); err != nil {
				t.Fatal(err)
			}
		}, http.StatusServiceUnavailable},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			service := startService(t, "exit 0\n")
			tt.mutate(t, service.engine)
			response, body := service.do(t, http.MethodGet, "/readyz", nil)
			if response.StatusCode != tt.status {
				t.Fatalf("GET /readyz = %d %s, want %d", response.StatusCode, body, tt.status)
			}
		})
	}
}

func TestUnknownRoutesAndMethods(t *testing.T) {
	service := startService(t, "exit 0\n")
	for _, tt := range []struct{ method, path string }{
		{http.MethodGet, "/v1/compile"},
		{http.MethodPut, "/v1/compile/abc"},
		{http.MethodGet, "/v1/unknown"},
	} {
		response, _ := service.do(t, tt.method, tt.path, nil)
		if response.StatusCode < 400 || response.StatusCode >= 500 {
			t.Errorf("%s %s = %d, want a client error", tt.method, tt.path, response.StatusCode)
		}
	}
}
