package engine

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

// Outcome classifies how a compilation ended.
type Outcome string

// Compilation outcomes, reported to clients as the response error code.
const (
	OutcomeOK            Outcome = ""
	OutcomeFailed        Outcome = "failed"
	OutcomeTimeout       Outcome = "timeout"
	OutcomeCancelled     Outcome = "cancelled"
	OutcomeEngineMissing Outcome = "engine_missing"
)

const (
	defaultKillGrace = 2 * time.Second
	maxStreamBytes   = 4 << 20
)

// passedEnvironment lists the service variables an engine process inherits.
// Everything else is withheld, so a document cannot read service
// configuration through /proc.
var passedEnvironment = []string{
	"PATH", "HOME", "LANG", "LC_ALL", "TZ",
	"SSL_CERT_FILE", "SSL_CERT_DIR",
	"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
}

var errTimeout = errors.New("compilation timed out")

// Engine runs Tectonic and the SyncTeX utility. Binary and Synctex name the
// executables, CacheDir is the persistent Tectonic cache shared by all
// compilations, WorkDir holds the per-request scratch directories (the
// system temporary directory when empty) and KillGrace bounds how long a
// stopped process group may take to exit after SIGTERM.
type Engine struct {
	Binary    string
	Synctex   string
	CacheDir  string
	WorkDir   string
	KillGrace time.Duration
}

// CompileOptions controls one compilation.
type CompileOptions struct {
	Timeout time.Duration
	Synctex bool
}

// Result describes a finished compilation. PDF and Synctex are set only for
// OutcomeOK; ExitCode is nil when the engine did not exit on its own.
type Result struct {
	Outcome  Outcome
	PDF      []byte
	Synctex  []byte
	Log      string
	ExitCode *int
	Duration time.Duration
}

// Ready reports whether the engine binary is installed and the cache
// directory accepts new files.
func (e *Engine) Ready() error {
	if _, err := exec.LookPath(e.Binary); err != nil {
		return fmt.Errorf("engine binary: %w", err)
	}
	probe, err := os.CreateTemp(e.CacheDir, ".ready-*")
	if err != nil {
		return fmt.Errorf("cache directory: %w", err)
	}
	name := probe.Name()
	probe.Close()
	return os.Remove(name)
}

// Compile writes the project into a fresh scratch directory and runs the
// engine on main.tex. The error is non-nil only when the service itself
// failed; engine failures are reported through Result.Outcome.
func (e *Engine) Compile(ctx context.Context, files []File, opts CompileOptions) (Result, error) {
	started := time.Now()
	dir, err := scratchDir(e.WorkDir, "compile-")
	if err != nil {
		return Result{}, fmt.Errorf("create scratch directory: %w", err)
	}
	defer os.RemoveAll(dir)
	if err := Materialize(dir, files); err != nil {
		return Result{}, fmt.Errorf("write project: %w", err)
	}
	result, err := e.run(ctx, dir, opts)
	result.Duration = time.Since(started)
	return result, err
}

func (e *Engine) run(ctx context.Context, dir string, opts CompileOptions) (Result, error) {
	ctx, cancel := context.WithTimeoutCause(ctx, opts.Timeout, errTimeout)
	defer cancel()
	args := []string{"--untrusted", "--keep-intermediates"}
	if opts.Synctex {
		args = append(args, "--synctex")
	}
	cmd := exec.Command(e.Binary, append(args, EntryPoint)...)
	cmd.Dir = dir
	cmd.Env = e.environment()
	stdout, stderr := newLogBuffer(maxStreamBytes), newLogBuffer(maxStreamBytes)
	cmd.Stdout, cmd.Stderr = stdout, stderr
	stopped, runErr := runGroup(ctx, cmd, e.killGrace())

	switch {
	case isMissingExecutable(runErr):
		return Result{Outcome: OutcomeEngineMissing, Log: runErr.Error()}, nil
	case stopped:
		outcome := OutcomeCancelled
		if errors.Is(context.Cause(ctx), errTimeout) {
			outcome = OutcomeTimeout
		}
		return Result{Outcome: outcome, Log: stdout.String() + "\n" + stderr.String()}, nil
	case cmd.ProcessState == nil:
		return Result{}, fmt.Errorf("start engine: %w", runErr)
	}

	code := cmd.ProcessState.ExitCode()
	result := Result{
		Outcome:  OutcomeFailed,
		Log:      stdout.String() + "\n" + stderr.String(),
		ExitCode: &code,
	}
	if code != 0 {
		return result, nil
	}
	pdf, err := os.ReadFile(filepath.Join(dir, "main.pdf"))
	if errors.Is(err, fs.ErrNotExist) {
		return result, nil
	}
	if err != nil {
		return result, fmt.Errorf("read PDF: %w", err)
	}
	result.Outcome, result.PDF = OutcomeOK, pdf
	if opts.Synctex {
		result.Synctex = readSynctex(dir)
	}
	return result, nil
}

func (e *Engine) killGrace() time.Duration {
	if e.KillGrace > 0 {
		return e.KillGrace
	}
	return defaultKillGrace
}

func (e *Engine) environment() []string {
	env := make([]string, 0, len(passedEnvironment)+2)
	for _, key := range passedEnvironment {
		if value, ok := os.LookupEnv(key); ok {
			env = append(env, key+"="+value)
		}
	}
	return append(env, "XDG_CACHE_HOME="+e.CacheDir, "TECTONIC_CACHE_DIR="+e.CacheDir)
}

func isMissingExecutable(err error) bool {
	return errors.Is(err, exec.ErrNotFound) || errors.Is(err, fs.ErrNotExist)
}

func readSynctex(dir string) []byte {
	compressed, err := os.ReadFile(filepath.Join(dir, "main.synctex.gz"))
	if err != nil {
		return nil
	}
	normalized, err := NormalizeSynctex(compressed, dir)
	if err != nil {
		return nil
	}
	return normalized
}
