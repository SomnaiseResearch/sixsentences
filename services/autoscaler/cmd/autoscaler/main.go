// Command autoscaler adds and removes replicas of the SixSentences API
// services and workers in the Compose project it runs in, following their CPU
// load and job queues. Run it without arguments to scale, or as
// "autoscaler healthcheck" to check that a running instance's control loop
// is alive.
package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/scaler"
)

func main() {
	if len(os.Args) > 1 {
		if len(os.Args) == 2 && os.Args[1] == "healthcheck" {
			os.Exit(healthcheck(os.Getenv, time.Now()))
		}
		fmt.Fprintln(os.Stderr, "usage: autoscaler [healthcheck]")
		os.Exit(2)
	}
	cfg, err := loadConfig(os.Getenv)
	logger := slog.New(slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{Level: cfg.LogLevel}))
	if err != nil {
		logger.Error("invalid configuration", "error", err.Error())
		os.Exit(1)
	}
	run(cfg, logger)
}

// run scales until SIGTERM or SIGINT and returns once the scaling actions in
// progress have ended or the shutdown timeout has passed. A second signal
// ends the process at once.
func run(cfg config, logger *slog.Logger) {
	signals, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	context.AfterFunc(signals, stop)
	logger.Info("starting",
		"services", describe(cfg.Services),
		"interval", cfg.Interval.String(),
		"cpu_up_threshold", cfg.Rules.CPUUp,
		"cpu_down_threshold", cfg.Rules.CPUDown,
		"worker_concurrency", cfg.Rules.Concurrency,
		"up_intervals", cfg.Rules.UpIntervals,
		"down_window", cfg.Rules.DownWindow.String(),
		"up_cooldown", cfg.Rules.UpCooldown.String(),
		"down_cooldown", cfg.Rules.DownCooldown.String(),
		"memory_reserve", policy.FormatBytes(cfg.MemoryReserve),
	)
	scaler.New(scaler.Config{
		Services:        cfg.Services,
		Rules:           cfg.Rules,
		Lanes:           scaler.WorkerLanes(),
		Interval:        cfg.Interval,
		MemoryReserve:   cfg.MemoryReserve,
		Project:         cfg.Project,
		Heartbeat:       cfg.Heartbeat,
		ShutdownTimeout: cfg.ShutdownTimeout,
		Logger:          logger,
	}, docker.New(cfg.Socket)).Run(signals)
	logger.Info("stopped")
}

// describe renders the managed services as service=min-max entries, the
// format of AUTOSCALER_REPLICAS.
func describe(services []policy.Service) string {
	entries := make([]string, len(services))
	for i, svc := range services {
		entries[i] = fmt.Sprintf("%s=%d-%d", svc.Name, svc.Min, svc.Max)
	}
	return strings.Join(entries, ",")
}

// healthcheck reports, as the exit code of a container health check, whether
// the control loop rewrote its heartbeat file within the last three
// intervals.
func healthcheck(getenv func(string) string, now time.Time) int {
	cfg, err := loadConfig(getenv)
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck:", err)
		return 1
	}
	info, err := os.Stat(cfg.Heartbeat)
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck:", err)
		return 1
	}
	if age := now.Sub(info.ModTime()); age > 3*cfg.Interval {
		fmt.Fprintf(os.Stderr, "healthcheck: the control loop last ran %s ago\n", age.Round(time.Second))
		return 1
	}
	return 0
}
