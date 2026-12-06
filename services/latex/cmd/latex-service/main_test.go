package main

import (
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func TestHealthcheck(t *testing.T) {
	tests := []struct {
		name   string
		status int
		want   int
	}{
		{"ready", http.StatusOK, 0},
		{"not ready", http.StatusServiceUnavailable, 1},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/readyz" {
					http.NotFound(w, r)
					return
				}
				w.WriteHeader(tt.status)
			}))
			defer server.Close()
			_, port, err := net.SplitHostPort(server.Listener.Addr().String())
			if err != nil {
				t.Fatal(err)
			}
			if got := healthcheck(":" + port); got != tt.want {
				t.Fatalf("healthcheck = %d, want %d", got, tt.want)
			}
		})
	}
	if got := healthcheck("127.0.0.1:1"); got != 1 {
		t.Fatalf("healthcheck without a listener = %d, want 1", got)
	}
}

func TestRunServesUntilSIGTERM(t *testing.T) {
	dir := t.TempDir()
	marker := filepath.Join(dir, "warm-up-started")
	engine := filepath.Join(dir, "tectonic")
	if err := os.WriteFile(engine, []byte("#!/bin/sh\ntouch '"+marker+"'\nexec sleep 30\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := listener.Addr().String()
	listener.Close()
	t.Setenv("LATEX_ADDR", addr)
	t.Setenv("LATEX_CACHE_DIR", filepath.Join(dir, "cache"))
	t.Setenv("LATEX_ENGINE", engine)
	t.Setenv("LATEX_WARMUP", "true")
	t.Setenv("LATEX_SHUTDOWN_TIMEOUT", "1s")

	done := make(chan error, 1)
	go func() { done <- run(slog.New(slog.DiscardHandler)) }()
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := os.Stat(marker); err == nil {
			break
		}
		select {
		case err := <-done:
			t.Fatalf("run returned early: %v", err)
		default:
		}
		if time.Now().After(deadline) {
			t.Fatal("the warm-up compile did not start")
		}
		time.Sleep(10 * time.Millisecond)
	}
	response, err := http.Get("http://" + addr + "/readyz")
	if err != nil {
		t.Fatal(err)
	}
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("GET /readyz = %d, want 200", response.StatusCode)
	}

	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("run = %v, want a clean shutdown", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("run did not stop after SIGTERM")
	}
}
