package engine

import (
	"bytes"
	"compress/gzip"
	"context"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// successScript writes a PDF and SyncTeX data that name the absolute compile
// directory, the way Tectonic does.
const successScript = `echo "args: $*"
printf '%%PDF-1.4 fake\n' > main.pdf
root="$(pwd -P)"
printf 'SyncTeX Version:1\nInput:1:%s/main.tex\nInput:2:%s/chapters/intro.tex\n' "$root" "$root" | gzip -c > main.synctex.gz
echo "note: Writing main.pdf" >&2
`

func writeScript(t *testing.T, body string) string {
	t.Helper()
	name := filepath.Join(t.TempDir(), "fake-tool")
	if err := os.WriteFile(name, []byte("#!/bin/sh\n"+body), 0o755); err != nil {
		t.Fatal(err)
	}
	return name
}

func testEngine(t *testing.T, script string) *Engine {
	t.Helper()
	return &Engine{
		Binary:    writeScript(t, script),
		Synctex:   writeScript(t, "exit 1\n"),
		CacheDir:  t.TempDir(),
		WorkDir:   t.TempDir(),
		KillGrace: 200 * time.Millisecond,
	}
}

func project(main string) []File {
	return []File{
		{Path: "main.tex", Data: []byte(main)},
		{Path: "chapters/intro.tex", Data: []byte("Intro")},
	}
}

func gunzip(t *testing.T, data []byte) string {
	t.Helper()
	reader, err := gzip.NewReader(bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	inflated, err := io.ReadAll(reader)
	if err != nil {
		t.Fatal(err)
	}
	return string(inflated)
}

func TestCompile(t *testing.T) {
	tests := []struct {
		name        string
		script      string
		options     CompileOptions
		wantOutcome Outcome
		wantExit    int
		wantLog     []string
		wantPDF     bool
		wantSynctex bool
	}{
		{
			name:        "success with SyncTeX",
			script:      successScript,
			options:     CompileOptions{Timeout: 10 * time.Second, Synctex: true},
			wantOutcome: OutcomeOK,
			wantLog:     []string{"args: --untrusted --keep-intermediates --synctex main.tex", "note: Writing main.pdf"},
			wantPDF:     true,
			wantSynctex: true,
		},
		{
			name:        "success without SyncTeX",
			script:      successScript,
			options:     CompileOptions{Timeout: 10 * time.Second},
			wantOutcome: OutcomeOK,
			wantLog:     []string{"args: --untrusted --keep-intermediates main.tex"},
			wantPDF:     true,
		},
		{
			name: "failure keeps the log",
			script: `printf '%s\n' '! Undefined control sequence.' 'l.3 \foo'
printf '%s\n' 'error: main.tex:3: Undefined control sequence' >&2
exit 1
`,
			options:     CompileOptions{Timeout: 10 * time.Second, Synctex: true},
			wantOutcome: OutcomeFailed,
			wantExit:    1,
			wantLog:     []string{"! Undefined control sequence.\nl.3 \\foo\n\nerror: main.tex:3: Undefined control sequence"},
		},
		{
			name:        "success status without a PDF",
			script:      "echo 'nothing written'\n",
			options:     CompileOptions{Timeout: 10 * time.Second},
			wantOutcome: OutcomeFailed,
			wantLog:     []string{"nothing written"},
		},
		{
			name:        "timeout",
			script:      "echo started\nexec sleep 30\n",
			options:     CompileOptions{Timeout: 300 * time.Millisecond},
			wantOutcome: OutcomeTimeout,
			wantExit:    -1,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			engine := testEngine(t, tt.script)
			started := time.Now()
			result, err := engine.Compile(context.Background(), project(`\documentclass{article}`), tt.options)
			if err != nil {
				t.Fatal(err)
			}
			if result.Outcome != tt.wantOutcome {
				t.Fatalf("outcome = %q, want %q (log %q)", result.Outcome, tt.wantOutcome, result.Log)
			}
			if tt.wantExit == -1 {
				if result.ExitCode != nil {
					t.Errorf("exit code = %d, want none", *result.ExitCode)
				}
			} else if result.ExitCode == nil || *result.ExitCode != tt.wantExit {
				t.Errorf("exit code = %v, want %d", result.ExitCode, tt.wantExit)
			}
			for _, fragment := range tt.wantLog {
				if !strings.Contains(result.Log, fragment) {
					t.Errorf("log %q does not contain %q", result.Log, fragment)
				}
			}
			if got := result.PDF != nil; got != tt.wantPDF {
				t.Errorf("PDF present = %v, want %v", got, tt.wantPDF)
			}
			if got := result.Synctex != nil; got != tt.wantSynctex {
				t.Errorf("SyncTeX present = %v, want %v", got, tt.wantSynctex)
			}
			if time.Since(started) > 5*time.Second {
				t.Errorf("compile took %s", time.Since(started))
			}
			entries, err := os.ReadDir(engine.WorkDir)
			if err != nil || len(entries) != 0 {
				t.Errorf("scratch directories left behind: %v %v", entries, err)
			}
		})
	}
}

func TestCompileNormalizesSynctexPaths(t *testing.T) {
	engine := testEngine(t, successScript)
	result, err := engine.Compile(context.Background(), project("x"), CompileOptions{Timeout: 10 * time.Second, Synctex: true})
	if err != nil {
		t.Fatal(err)
	}
	if got := string(result.PDF); got != "%PDF-1.4 fake\n" {
		t.Fatalf("PDF = %q", got)
	}
	want := "SyncTeX Version:1\nInput:1:main.tex\nInput:2:chapters/intro.tex\n"
	if got := gunzip(t, result.Synctex); got != want {
		t.Fatalf("SyncTeX = %q, want %q", got, want)
	}
}

func TestCompileMissingEngine(t *testing.T) {
	engine := testEngine(t, "exit 0\n")
	engine.Binary = filepath.Join(t.TempDir(), "tectonic")
	result, err := engine.Compile(context.Background(), project("x"), CompileOptions{Timeout: time.Second})
	if err != nil {
		t.Fatal(err)
	}
	if result.Outcome != OutcomeEngineMissing {
		t.Fatalf("outcome = %q, want %q", result.Outcome, OutcomeEngineMissing)
	}
}

func TestCompilePassesOnlyAllowedEnvironment(t *testing.T) {
	t.Setenv("LATEX_TEST_SECRET", "must-not-leak")
	engine := testEngine(t, "env\nexit 1\n")
	result, err := engine.Compile(context.Background(), project("x"), CompileOptions{Timeout: 10 * time.Second})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(result.Log, "must-not-leak") {
		t.Fatal("the engine inherited an unrelated service variable")
	}
	for _, want := range []string{"XDG_CACHE_HOME=" + engine.CacheDir, "TECTONIC_CACHE_DIR=" + engine.CacheDir, "PATH="} {
		if !strings.Contains(result.Log, want) {
			t.Errorf("engine environment lacks %q", want)
		}
	}
}

func TestCompileCancelKillsTheProcessGroup(t *testing.T) {
	pidFile := filepath.Join(t.TempDir(), "child.pid")
	engine := testEngine(t, "sleep 30 &\necho $! > '"+pidFile+"'\nwait\n")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan Result, 1)
	go func() {
		result, err := engine.Compile(ctx, project("x"), CompileOptions{Timeout: time.Minute})
		if err != nil {
			t.Error(err)
		}
		done <- result
	}()
	pid := waitForPID(t, pidFile)
	cancel()
	select {
	case result := <-done:
		if result.Outcome != OutcomeCancelled {
			t.Fatalf("outcome = %q, want %q", result.Outcome, OutcomeCancelled)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("cancellation did not stop the compilation")
	}
	deadline := time.Now().Add(5 * time.Second)
	for syscall.Kill(pid, 0) == nil {
		if time.Now().After(deadline) {
			t.Fatalf("background process %d survived the cancellation", pid)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func waitForPID(t *testing.T, name string) int {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		data, err := os.ReadFile(name)
		if pid, convErr := strconv.Atoi(strings.TrimSpace(string(data))); err == nil && convErr == nil {
			return pid
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("the fake engine did not start")
	return 0
}

func TestReady(t *testing.T) {
	engine := testEngine(t, "exit 0\n")
	if err := engine.Ready(); err != nil {
		t.Fatalf("Ready() = %v", err)
	}

	missing := *engine
	missing.Binary = filepath.Join(t.TempDir(), "tectonic")
	if err := missing.Ready(); err == nil {
		t.Fatal("Ready() succeeded without an engine binary")
	}

	unwritable := *engine
	unwritable.CacheDir = filepath.Join(t.TempDir(), "file")
	if err := os.WriteFile(unwritable.CacheDir, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := unwritable.Ready(); err == nil || !strings.Contains(err.Error(), "cache directory") {
		t.Fatalf("Ready() = %v, want a cache directory error", err)
	}
}
