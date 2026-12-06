package main

import (
	"bytes"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/dockertest"
)

func TestHealthcheck(t *testing.T) {
	heartbeat := filepath.Join(t.TempDir(), "heartbeat")
	values := map[string]string{"AUTOSCALER_HEARTBEAT_FILE": heartbeat, "AUTOSCALER_INTERVAL": "10s"}
	now := time.Now()
	if got := healthcheck(env(values), now); got != 1 {
		t.Fatalf("healthcheck without a heartbeat = %d, want 1", got)
	}
	if err := os.WriteFile(heartbeat, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := healthcheck(env(values), now); got != 0 {
		t.Fatalf("healthcheck with a fresh heartbeat = %d, want 0", got)
	}
	if got := healthcheck(env(values), now.Add(29*time.Second)); got != 0 {
		t.Fatalf("healthcheck within three intervals = %d, want 0", got)
	}
	if got := healthcheck(env(values), now.Add(31*time.Second)); got != 1 {
		t.Fatalf("healthcheck after three intervals = %d, want 1", got)
	}
	values["AUTOSCALER_INTERVAL"] = "never"
	if got := healthcheck(env(values), now); got != 1 {
		t.Fatalf("healthcheck with an invalid configuration = %d, want 1", got)
	}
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

func TestRunScalesUntilSIGTERM(t *testing.T) {
	daemon := dockertest.New(t)
	daemon.Add(&dockertest.Container{
		Name:   "six-library-1",
		Labels: map[string]string{"com.docker.compose.project": "six", "com.docker.compose.service": "library", "com.docker.compose.container-number": "1"},
	})
	heartbeat := filepath.Join(t.TempDir(), "heartbeat")
	cfg, err := loadConfig(env(map[string]string{
		"AUTOSCALER_DOCKER_SOCKET":  daemon.Socket,
		"AUTOSCALER_PROJECT":        "six",
		"AUTOSCALER_HEARTBEAT_FILE": heartbeat,
		"AUTOSCALER_INTERVAL":       "1s",
	}))
	if err != nil {
		t.Fatal(err)
	}
	logs := &syncBuffer{}
	done := make(chan struct{})
	go func() {
		run(cfg, slog.New(slog.NewJSONHandler(logs, nil)))
		close(done)
	}()
	deadline := time.Now().Add(5 * time.Second)
	for daemon.Count("GET /containers/json") < 2 {
		select {
		case <-done:
			t.Fatalf("run returned early: %s", logs.String())
		default:
		}
		if time.Now().After(deadline) {
			t.Fatalf("the loop did not run twice: %s", logs.String())
		}
		time.Sleep(10 * time.Millisecond)
	}
	if _, err := os.Stat(heartbeat); err != nil {
		t.Fatalf("no heartbeat: %v", err)
	}
	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("run did not stop after SIGTERM")
	}
	output := logs.String()
	for _, part := range []string{
		`"msg":"starting"`,
		`"services":"identity=1-2,library=1-4,research=1-4,writing=1-3,datahub=1-3,platform=1-2,worker-chat=1-3,worker-research=1-4,worker-background=1-3"`,
		`"memory_reserve":"1.0 GiB"`,
		`"msg":"decision","service":"library"`,
		`"msg":"stopped"`,
	} {
		if !strings.Contains(output, part) {
			t.Errorf("log does not contain %s:\n%s", part, output)
		}
	}
}
