// Command latex-service compiles LaTeX projects for the SixSentences workspace
// over HTTP. Run it without arguments to serve, or as "latex-service
// healthcheck" to probe the readiness endpoint of a running instance.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/latex/internal/api"
	"github.com/SomnaiseResearch/sixsentences/services/latex/internal/engine"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		os.Exit(healthcheck(os.Getenv("LATEX_ADDR")))
	}
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if err := run(logger); err != nil {
		logger.Error("service stopped", "error", err)
		os.Exit(1)
	}
}

// run serves until SIGTERM or SIGINT and returns once background work has
// stopped.
func run(logger *slog.Logger) error {
	cfg, err := loadConfig(os.Getenv)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(cfg.CacheDir, 0o700); err != nil {
		return fmt.Errorf("create cache directory: %w", err)
	}
	server := api.New(api.Config{
		Engine:        &engine.Engine{Binary: cfg.Engine, Synctex: cfg.Synctex, CacheDir: cfg.CacheDir},
		Limits:        engine.DefaultLimits(),
		MaxConcurrent: cfg.MaxConcurrent,
		QueueTimeout:  cfg.QueueTimeout,
		Logger:        logger,
	})
	signals, stopSignals := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stopSignals()
	work, cancelWork := context.WithCancel(context.Background())
	defer cancelWork()

	listener, err := net.Listen("tcp", cfg.Addr)
	if err != nil {
		return err
	}
	logger.Info("listening",
		"addr", listener.Addr().String(),
		"max_concurrent", cfg.MaxConcurrent,
		"queue_timeout", cfg.QueueTimeout.String(),
		"cache_dir", cfg.CacheDir,
		"warmup", cfg.Warmup,
	)
	var background sync.WaitGroup
	if cfg.Warmup {
		background.Go(func() { server.Warmup(work) })
	}
	defer func() {
		cancelWork()
		background.Wait()
	}()
	httpServer := newHTTPServer(cfg, server.Handler(), work, logger)
	return serve(signals, httpServer, listener, cfg.ShutdownTimeout, cancelWork, logger)
}

// newHTTPServer derives every request context from work, so cancelling work
// stops all running compilations.
func newHTTPServer(cfg config, handler http.Handler, work context.Context, logger *slog.Logger) *http.Server {
	return &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
		WriteTimeout:      cfg.QueueTimeout + api.MaxCompileTimeout + 2*time.Minute,
		IdleTimeout:       2 * time.Minute,
		BaseContext:       func(net.Listener) context.Context { return work },
		ErrorLog:          slog.NewLogLogger(logger.Handler(), slog.LevelWarn),
	}
}

// serve runs httpServer until signals ends. Shutdown stops accepting
// requests, lets running ones finish within drain and then cancels work,
// which kills the process groups of the remaining compilations.
func serve(signals context.Context, httpServer *http.Server, listener net.Listener, drain time.Duration, cancelWork context.CancelFunc, logger *slog.Logger) error {
	served := make(chan error, 1)
	go func() { served <- httpServer.Serve(listener) }()
	select {
	case err := <-served:
		return err
	case <-signals.Done():
	}
	logger.Info("shutting down", "drain_timeout", drain.String())
	drained := time.AfterFunc(drain, cancelWork)
	defer drained.Stop()
	shutdown, cancelShutdown := context.WithTimeout(context.Background(), drain+10*time.Second)
	defer cancelShutdown()
	if err := httpServer.Shutdown(shutdown); err != nil {
		return fmt.Errorf("shutdown: %w", err)
	}
	if err := <-served; !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	logger.Info("stopped")
	return nil
}

// healthcheck probes /readyz of the instance listening on addr and returns
// the process exit code for a container health check.
func healthcheck(addr string) int {
	host, port, err := net.SplitHostPort(valueOr(addr, ":8080"))
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck:", err)
		return 1
	}
	if ip := net.ParseIP(host); host == "" || (ip != nil && ip.IsUnspecified()) {
		host = "127.0.0.1"
	}
	client := &http.Client{Timeout: 3 * time.Second}
	response, err := client.Get("http://" + net.JoinHostPort(host, port) + "/readyz")
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck:", err)
		return 1
	}
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		fmt.Fprintln(os.Stderr, "healthcheck: not ready:", response.Status)
		return 1
	}
	return 0
}
