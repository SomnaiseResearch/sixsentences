package api

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/base64"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func mainFile(content string) compileFile {
	return compileFile{Path: "main.tex", Data: []byte(content)}
}

// slowScript signals that it started by creating marker, then runs until it is
// stopped.
func slowScript(marker string) string {
	return "touch '" + marker + "'\nexec sleep 30\n"
}

func waitForFile(t *testing.T, name string) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if _, err := os.Stat(name); err == nil {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("%s did not appear", name)
}

type pending struct {
	response *http.Response
	body     []byte
}

func (s *testService) compileAsync(t *testing.T, request compileRequest) <-chan pending {
	t.Helper()
	result := make(chan pending, 1)
	go func() {
		response, body := s.do(t, http.MethodPost, "/v1/compile", request)
		result <- pending{response, body}
	}()
	return result
}

func receive(t *testing.T, result <-chan pending) pending {
	t.Helper()
	select {
	case got := <-result:
		return got
	case <-time.After(10 * time.Second):
		t.Fatal("the compile request did not finish")
		return pending{}
	}
}

func TestCompileOutcomes(t *testing.T) {
	tests := []struct {
		name        string
		script      string
		request     compileRequest
		wantError   string
		wantLog     string
		wantExit    *int
		wantPDF     string
		wantSynctex string
	}{
		{
			name:        "success",
			script:      successScript,
			request:     compileRequest{ID: "ok-1", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 10},
			wantLog:     "note: Writing main.pdf",
			wantExit:    new(0),
			wantPDF:     "%PDF-1.4 fake\n",
			wantSynctex: "Input:1:main.tex\n",
		},
		{
			name:      "failure with log",
			script:    "printf '%s\\n' '! Undefined control sequence.' 'l.7 \\foo'\nexit 1\n",
			request:   compileRequest{ID: "fail-1", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 10},
			wantError: "failed",
			wantLog:   "! Undefined control sequence.\nl.7 \\foo",
			wantExit:  new(1),
		},
		{
			name:      "timeout",
			script:    "exec sleep 30\n",
			request:   compileRequest{ID: "slow-1", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 1},
			wantError: "timeout",
		},
		{
			name:      "engine missing",
			script:    "",
			request:   compileRequest{ID: "missing-1", Files: []compileFile{mainFile("x")}},
			wantError: "engine_missing",
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			service := startService(t, tt.script)
			if tt.script == "" {
				service.engine.Binary = filepath.Join(t.TempDir(), "tectonic")
			}
			response, body := service.do(t, http.MethodPost, "/v1/compile", tt.request)
			if response.StatusCode != http.StatusOK {
				t.Fatalf("status = %d %s", response.StatusCode, body)
			}
			got := decode[compileResponse](t, body)
			if got.Error != tt.wantError || got.OK != (tt.wantError == "") {
				t.Fatalf("ok=%v error=%q, want error %q (log %q)", got.OK, got.Error, tt.wantError, got.Log)
			}
			if !strings.Contains(got.Log, tt.wantLog) {
				t.Errorf("log %q does not contain %q", got.Log, tt.wantLog)
			}
			if (got.ExitCode == nil) != (tt.wantExit == nil) || got.ExitCode != nil && *got.ExitCode != *tt.wantExit {
				t.Errorf("exit code = %v, want %v", got.ExitCode, tt.wantExit)
			}
			if string(got.PDF) != tt.wantPDF {
				t.Errorf("pdf = %q, want %q", got.PDF, tt.wantPDF)
			}
			if tt.wantSynctex != "" {
				reader, err := gzip.NewReader(bytes.NewReader(got.Synctex))
				if err != nil {
					t.Fatal(err)
				}
				inflated, _ := io.ReadAll(reader)
				if string(inflated) != tt.wantSynctex {
					t.Errorf("synctex = %q, want %q", inflated, tt.wantSynctex)
				}
			}
		})
	}
}

func TestCompileResponseShape(t *testing.T) {
	service := startService(t, successScript)
	_, body := service.do(t, http.MethodPost, "/v1/compile", compileRequest{Files: []compileFile{mainFile("x")}})
	raw := decode[map[string]any](t, body)
	for _, key := range []string{"ok", "pdf", "synctex", "log", "exit_code", "duration_ms", "error"} {
		if _, ok := raw[key]; !ok {
			t.Errorf("response lacks %q: %s", key, body)
		}
	}
	pdf, _ := raw["pdf"].(string)
	if decoded, err := base64.StdEncoding.DecodeString(pdf); err != nil || !strings.HasPrefix(string(decoded), "%PDF") {
		t.Errorf("pdf is not base64 PDF data: %q", pdf)
	}
}

func TestCompileRejectsInvalidRequests(t *testing.T) {
	data := base64.StdEncoding.EncodeToString([]byte("x"))
	tests := []struct {
		name    string
		body    string
		status  int
		wantLog string
	}{
		{"parent traversal", `{"files":[{"path":"main.tex","data":"` + data + `"},{"path":"../escape.tex","data":"` + data + `"}]}`, 400, "not a clean relative path"},
		{"absolute path", `{"files":[{"path":"main.tex","data":"` + data + `"},{"path":"/etc/passwd","data":"` + data + `"}]}`, 400, "is absolute"},
		{"nul byte", `{"files":[{"path":"main.tex\u0000.png","data":"` + data + `"}]}`, 400, "control character"},
		{"backslash", `{"files":[{"path":"main.tex","data":"` + data + `"},{"path":"a\\b.tex","data":"` + data + `"}]}`, 400, "backslash"},
		{"no entry point", `{"files":[{"path":"other.tex","data":"` + data + `"}]}`, 400, "no main.tex"},
		{"duplicate path", `{"files":[{"path":"main.tex","data":"` + data + `"},{"path":"main.tex","data":"` + data + `"}]}`, 400, "more than once"},
		{"invalid id", `{"id":"../x","files":[{"path":"main.tex","data":"` + data + `"}]}`, 400, "id must be"},
		{"timeout too long", `{"timeout_seconds":901,"files":[{"path":"main.tex","data":"` + data + `"}]}`, 400, "timeout_seconds"},
		{"negative timeout", `{"timeout_seconds":-1,"files":[{"path":"main.tex","data":"` + data + `"}]}`, 400, "timeout_seconds"},
		{"overflowing timeout", `{"timeout_seconds":9223372037,"files":[{"path":"main.tex","data":"` + data + `"}]}`, 400, "timeout_seconds"},
		{"unknown field", `{"files":[],"shell_escape":true}`, 400, "unknown field"},
		{"trailing data", `{"files":[]} {}`, 400, "exactly one JSON object"},
		{"malformed JSON", `{"files":`, 400, "invalid request"},
		{"data is not base64", `{"files":[{"path":"main.tex","data":"!!!"}]}`, 400, "invalid request"},
		{"body too large", `{"files":[{"path":"main.tex","data":"` + strings.Repeat("A", 1<<20) + `"}]}`, 413, "request body too large"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			service := startService(t, successScript)
			response, body := service.do(t, http.MethodPost, "/v1/compile", tt.body)
			if response.StatusCode != tt.status {
				t.Fatalf("status = %d %s, want %d", response.StatusCode, body, tt.status)
			}
			got := decode[compileResponse](t, body)
			if got.Error != "invalid_project" || got.OK || !strings.Contains(got.Log, tt.wantLog) {
				t.Fatalf("response = %+v, want invalid_project mentioning %q", got, tt.wantLog)
			}
		})
	}
}

func TestCancelRunningCompile(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "started")
	service := startService(t, slowScript(marker))
	result := service.compileAsync(t, compileRequest{ID: "job-1", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 60})
	waitForFile(t, marker)

	response, _ := service.do(t, http.MethodDelete, "/v1/compile/job-1", nil)
	if response.StatusCode != http.StatusNoContent {
		t.Fatalf("DELETE status = %d, want 204", response.StatusCode)
	}
	finished := receive(t, result)
	if got := decode[compileResponse](t, finished.body); got.Error != "cancelled" || got.OK {
		t.Fatalf("response = %+v, want cancelled", got)
	}
	response, _ = service.do(t, http.MethodDelete, "/v1/compile/job-1", nil)
	if response.StatusCode != http.StatusNotFound {
		t.Fatalf("DELETE after completion = %d, want 404", response.StatusCode)
	}
}

func TestCancelUnknownCompile(t *testing.T) {
	service := startService(t, successScript)
	response, body := service.do(t, http.MethodDelete, "/v1/compile/never-started", nil)
	if response.StatusCode != http.StatusNotFound {
		t.Fatalf("status = %d %s, want 404", response.StatusCode, body)
	}
}

func TestQueueTimeoutReturnsBusy(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "started")
	service := startService(t, slowScript(marker), func(cfg *Config) {
		cfg.MaxConcurrent = 1
		cfg.QueueTimeout = 100 * time.Millisecond
	})
	first := service.compileAsync(t, compileRequest{ID: "first", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 60})
	waitForFile(t, marker)

	response, body := service.do(t, http.MethodPost, "/v1/compile", compileRequest{ID: "second", Files: []compileFile{mainFile("x")}})
	if response.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("status = %d %s, want 503", response.StatusCode, body)
	}
	if retry := response.Header.Get("Retry-After"); retry != "5" {
		t.Errorf("Retry-After = %q, want 5", retry)
	}
	if got := decode[compileResponse](t, body); got.Error != "busy" {
		t.Errorf("error = %q, want busy", got.Error)
	}

	service.do(t, http.MethodDelete, "/v1/compile/first", nil)
	receive(t, first)
}

func TestCancelQueuedCompile(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "started")
	service := startService(t, slowScript(marker), func(cfg *Config) {
		cfg.MaxConcurrent = 1
		cfg.QueueTimeout = 30 * time.Second
	})
	first := service.compileAsync(t, compileRequest{ID: "first", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 60})
	waitForFile(t, marker)
	queued := service.compileAsync(t, compileRequest{ID: "queued", Files: []compileFile{mainFile("x")}})

	deadline := time.Now().Add(5 * time.Second)
	for {
		response, _ := service.do(t, http.MethodDelete, "/v1/compile/queued", nil)
		if response.StatusCode == http.StatusNoContent {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("queued compile was never registered (last status %d)", response.StatusCode)
		}
		time.Sleep(10 * time.Millisecond)
	}
	if got := decode[compileResponse](t, receive(t, queued).body); got.Error != "cancelled" {
		t.Fatalf("queued compile error = %q, want cancelled", got.Error)
	}

	service.do(t, http.MethodDelete, "/v1/compile/first", nil)
	if got := decode[compileResponse](t, receive(t, first).body); got.Error != "cancelled" {
		t.Fatalf("running compile error = %q, want cancelled", got.Error)
	}
}

func TestDuplicateRunningIDIsRejected(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "started")
	service := startService(t, slowScript(marker))
	first := service.compileAsync(t, compileRequest{ID: "same", Files: []compileFile{mainFile("x")}, TimeoutSeconds: 60})
	waitForFile(t, marker)

	response, body := service.do(t, http.MethodPost, "/v1/compile", compileRequest{ID: "same", Files: []compileFile{mainFile("x")}})
	if response.StatusCode != http.StatusConflict {
		t.Fatalf("status = %d %s, want 409", response.StatusCode, body)
	}
	service.do(t, http.MethodDelete, "/v1/compile/same", nil)
	receive(t, first)
}

func TestLogsNeverContainProjectContent(t *testing.T) {
	for _, script := range []string{successScript, "cat main.tex\nexit 1\n"} {
		service := startService(t, script)
		service.do(t, http.MethodPost, "/v1/compile", compileRequest{Files: []compileFile{
			mainFile("confidential-manuscript-text"),
			{Path: "confidential-figure-name.png", Data: []byte("confidential-asset-bytes")},
		}})
		logs := service.logs.String()
		if !strings.Contains(logs, "compile finished") {
			t.Fatalf("expected a compile log line, got %s", logs)
		}
		for _, secret := range []string{"confidential-manuscript-text", "confidential-figure-name", "confidential-asset-bytes"} {
			if strings.Contains(logs, secret) {
				t.Fatalf("logs contain project content %q: %s", secret, logs)
			}
		}
	}
}

func TestWarmupCompilesOnceAndReleasesItsSlot(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "warmed")
	service := startService(t, "cp main.tex '"+marker+"'\n"+successScript, func(cfg *Config) {
		cfg.MaxConcurrent = 1
	})
	service.server.Warmup(context.Background())

	warmed, err := os.ReadFile(marker)
	if err != nil || !strings.Contains(string(warmed), `\documentclass{article}`) {
		t.Fatalf("warm-up did not compile the minimal document: %v", err)
	}
	if !strings.Contains(service.logs.String(), "warm-up compile finished") {
		t.Fatalf("warm-up outcome was not logged: %s", service.logs.String())
	}
	release, err := service.server.compiles.acquire(context.Background())
	if err != nil {
		t.Fatalf("warm-up kept its compile slot: %v", err)
	}
	release()
}

func TestWarmupStopsWithItsContext(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "started")
	service := startService(t, slowScript(marker))
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		service.server.Warmup(ctx)
		close(done)
	}()
	waitForFile(t, marker)
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("warm-up ignored cancellation")
	}
}
