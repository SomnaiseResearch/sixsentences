package main

import (
	"errors"
	"fmt"
	"log/slog"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/scaler"
)

// config is the autoscaler's configuration, read from AUTOSCALER_*
// variables and SIX_JOBS_WORKER_CONCURRENCY.
type config struct {
	Socket          string
	Project         string
	Heartbeat       string
	Interval        time.Duration
	ShutdownTimeout time.Duration
	MemoryReserve   uint64
	LogLevel        slog.Level
	Rules           policy.Rules
	Services        []policy.Service
}

// loadConfig reads the configuration through getenv and applies defaults for
// unset or empty variables.
func loadConfig(getenv func(string) string) (config, error) {
	cfg := config{
		Socket:          valueOr(getenv("AUTOSCALER_DOCKER_SOCKET"), "/var/run/docker.sock"),
		Project:         getenv("AUTOSCALER_PROJECT"),
		Heartbeat:       valueOr(getenv("AUTOSCALER_HEARTBEAT_FILE"), "/tmp/autoscaler-heartbeat"),
		Interval:        15 * time.Second,
		ShutdownTimeout: 30 * time.Second,
		MemoryReserve:   1 << 30,
		LogLevel:        slog.LevelInfo,
		Rules: policy.Rules{
			CPUUp:        0.75,
			CPUDown:      0.2,
			Concurrency:  2,
			UpIntervals:  2,
			DownWindow:   5 * time.Minute,
			UpCooldown:   time.Minute,
			DownCooldown: 5 * time.Minute,
		},
	}
	services, replicasErr := parseReplicas(getenv("AUTOSCALER_REPLICAS"), scaler.DefaultServices())
	cfg.Services = services
	errs := []error{
		replicasErr,
		parseDuration(getenv, "AUTOSCALER_INTERVAL", &cfg.Interval, time.Second),
		parseDuration(getenv, "AUTOSCALER_SHUTDOWN_TIMEOUT", &cfg.ShutdownTimeout, 0),
		parseDuration(getenv, "AUTOSCALER_DOWN_WINDOW", &cfg.Rules.DownWindow, 0),
		parseDuration(getenv, "AUTOSCALER_UP_COOLDOWN", &cfg.Rules.UpCooldown, 0),
		parseDuration(getenv, "AUTOSCALER_DOWN_COOLDOWN", &cfg.Rules.DownCooldown, 0),
		parseCores(getenv, "AUTOSCALER_CPU_UP_THRESHOLD", &cfg.Rules.CPUUp),
		parseCores(getenv, "AUTOSCALER_CPU_DOWN_THRESHOLD", &cfg.Rules.CPUDown),
		parseCount(getenv, "AUTOSCALER_UP_INTERVALS", &cfg.Rules.UpIntervals),
		parseCount(getenv, "SIX_JOBS_WORKER_CONCURRENCY", &cfg.Rules.Concurrency),
		parseBytes(getenv, "AUTOSCALER_MEMORY_RESERVE", &cfg.MemoryReserve),
		parseLevel(getenv, "AUTOSCALER_LOG_LEVEL", &cfg.LogLevel),
	}
	if cfg.Rules.CPUUp == 0 {
		errs = append(errs, errors.New("AUTOSCALER_CPU_UP_THRESHOLD must be above 0"))
	}
	if cfg.Rules.CPUDown*2 > cfg.Rules.CPUUp {
		errs = append(errs, fmt.Errorf("AUTOSCALER_CPU_DOWN_THRESHOLD (%g) must be at most half of AUTOSCALER_CPU_UP_THRESHOLD (%g), so that removing a replica cannot push the others above it", cfg.Rules.CPUDown, cfg.Rules.CPUUp))
	}
	return cfg, errors.Join(errs...)
}

// parseReplicas applies AUTOSCALER_REPLICAS, a comma-separated list of
// service=min-max entries such as "research=1-6,worker-research=2-8", to a
// copy of the default services. Services without an entry keep their
// defaults; services that are excluded or unknown are rejected.
func parseReplicas(value string, defaults []policy.Service) ([]policy.Service, error) {
	services := slices.Clone(defaults)
	if strings.TrimSpace(value) == "" {
		return services, nil
	}
	var errs []error
	seen := map[string]bool{}
	for entry := range strings.SplitSeq(value, ",") {
		entry = strings.TrimSpace(entry)
		name, bounds, ok := strings.Cut(entry, "=")
		name = strings.TrimSpace(name)
		lowText, highText, ranged := strings.Cut(bounds, "-")
		low, lowErr := strconv.Atoi(strings.TrimSpace(lowText))
		high, highErr := strconv.Atoi(strings.TrimSpace(highText))
		index := slices.IndexFunc(services, func(s policy.Service) bool { return s.Name == name })
		switch {
		case !ok || !ranged || lowErr != nil || highErr != nil:
			errs = append(errs, fmt.Errorf("AUTOSCALER_REPLICAS: %q is not service=min-max", entry))
		case scaler.Excluded[name] != "":
			errs = append(errs, fmt.Errorf("AUTOSCALER_REPLICAS: %s is never scaled: %s", name, scaler.Excluded[name]))
		case index < 0:
			errs = append(errs, fmt.Errorf("AUTOSCALER_REPLICAS: unknown service %q; the autoscaler manages %s", name, serviceNames(defaults)))
		case seen[name]:
			errs = append(errs, fmt.Errorf("AUTOSCALER_REPLICAS: %s is listed twice", name))
		case low < 1 || high < low || high > 1000:
			errs = append(errs, fmt.Errorf("AUTOSCALER_REPLICAS: %s needs 1 <= min <= max <= 1000, got %d-%d", name, low, high))
		default:
			seen[name] = true
			services[index].Min, services[index].Max = low, high
		}
	}
	return services, errors.Join(errs...)
}

func serviceNames(services []policy.Service) string {
	names := make([]string, len(services))
	for i, svc := range services {
		names[i] = svc.Name
	}
	return strings.Join(names, ", ")
}

// maxDuration bounds every duration setting, far above any useful value and
// far below an overflow.
const maxDuration = 7 * 24 * time.Hour

// parseDuration accepts a Go duration such as "45s" or a whole number of
// seconds between minimum and a week, and leaves target unchanged when the
// variable is unset.
func parseDuration(getenv func(string) string, key string, target *time.Duration, minimum time.Duration) error {
	value := getenv(key)
	if value == "" {
		return nil
	}
	parsed, err := time.ParseDuration(value)
	if seconds, atoiErr := strconv.Atoi(value); atoiErr == nil {
		parsed, err = time.Duration(seconds)*time.Second, nil
		if seconds > int(maxDuration/time.Second) {
			parsed = maxDuration + 1
		}
	}
	if err != nil || parsed < minimum || parsed > maxDuration {
		return fmt.Errorf("%s must be a duration between %s and %s such as 30s, got %q", key, minimum, maxDuration, value)
	}
	*target = parsed
	return nil
}

// parseCores accepts a non-negative number of CPU cores such as 0.75.
func parseCores(getenv func(string) string, key string, target *float64) error {
	value := getenv(key)
	if value == "" {
		return nil
	}
	parsed, err := strconv.ParseFloat(value, 64)
	if err != nil || parsed < 0 || math.IsInf(parsed, 0) || math.IsNaN(parsed) {
		return fmt.Errorf("%s must be a number of CPU cores such as 0.75, got %q", key, value)
	}
	*target = parsed
	return nil
}

// parseCount accepts a whole number from 1 to 1000.
func parseCount(getenv func(string) string, key string, target *int) error {
	value := getenv(key)
	if value == "" {
		return nil
	}
	parsed, err := strconv.Atoi(value)
	if err != nil || parsed < 1 || parsed > 1000 {
		return fmt.Errorf("%s must be a whole number from 1 to 1000, got %q", key, value)
	}
	*target = parsed
	return nil
}

var byteUnits = map[string]uint64{
	"": 1, "b": 1,
	"k": 1 << 10, "kib": 1 << 10,
	"m": 1 << 20, "mib": 1 << 20,
	"g": 1 << 30, "gib": 1 << 30,
	"t": 1 << 40, "tib": 1 << 40,
}

// parseBytes accepts a byte count with an optional binary unit, such as
// 1073741824, 512MiB or 2GiB.
func parseBytes(getenv func(string) string, key string, target *uint64) error {
	value := getenv(key)
	if value == "" {
		return nil
	}
	digits := strings.TrimRightFunc(value, func(r rune) bool { return r < '0' || r > '9' })
	unit, known := byteUnits[strings.ToLower(strings.TrimSpace(value[len(digits):]))]
	amount, err := strconv.ParseUint(digits, 10, 64)
	if !known || err != nil || amount > math.MaxUint64/unit {
		return fmt.Errorf("%s must be a size such as 1GiB or 512MiB, got %q", key, value)
	}
	*target = amount * unit
	return nil
}

// parseLevel accepts debug, info, warn or error.
func parseLevel(getenv func(string) string, key string, target *slog.Level) error {
	value := getenv(key)
	if value == "" {
		return nil
	}
	var level slog.Level
	if err := level.UnmarshalText([]byte(value)); err != nil {
		return fmt.Errorf("%s must be debug, info, warn or error, got %q", key, value)
	}
	*target = level
	return nil
}

func valueOr(value, fallback string) string {
	if value == "" {
		return fallback
	}
	return value
}
