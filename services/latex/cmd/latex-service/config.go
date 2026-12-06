package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"time"
)

// config is the service configuration read from LATEX_* environment variables.
type config struct {
	Addr            string
	CacheDir        string
	Engine          string
	Synctex         string
	MaxConcurrent   int
	QueueTimeout    time.Duration
	ShutdownTimeout time.Duration
	Warmup          bool
}

// loadConfig reads the configuration through getenv and applies defaults for
// unset or empty variables.
func loadConfig(getenv func(string) string) (config, error) {
	cfg := config{
		Addr:            valueOr(getenv("LATEX_ADDR"), ":8080"),
		Engine:          valueOr(getenv("LATEX_ENGINE"), "tectonic"),
		Synctex:         valueOr(getenv("LATEX_SYNCTEX"), "synctex"),
		MaxConcurrent:   runtime.NumCPU(),
		QueueTimeout:    30 * time.Second,
		ShutdownTimeout: 20 * time.Second,
		Warmup:          true,
	}
	var errs []error
	if value := getenv("LATEX_MAX_CONCURRENT"); value != "" {
		n, err := strconv.Atoi(value)
		if err != nil || n < 1 {
			errs = append(errs, fmt.Errorf("LATEX_MAX_CONCURRENT must be a positive integer, got %q", value))
		}
		cfg.MaxConcurrent = n
	}
	errs = append(errs,
		parseDuration(getenv, "LATEX_QUEUE_TIMEOUT", &cfg.QueueTimeout),
		parseDuration(getenv, "LATEX_SHUTDOWN_TIMEOUT", &cfg.ShutdownTimeout),
	)
	if value := getenv("LATEX_WARMUP"); value != "" {
		warmup, err := strconv.ParseBool(value)
		if err != nil {
			errs = append(errs, fmt.Errorf("LATEX_WARMUP must be true or false, got %q", value))
		}
		cfg.Warmup = warmup
	}
	cacheDir, err := resolveCacheDir(getenv("LATEX_CACHE_DIR"))
	if err != nil {
		errs = append(errs, err)
	}
	cfg.CacheDir = cacheDir
	return cfg, errors.Join(errs...)
}

// parseDuration accepts a Go duration such as "45s" or a whole number of
// seconds, and leaves target unchanged when the variable is unset.
func parseDuration(getenv func(string) string, key string, target *time.Duration) error {
	value := getenv(key)
	if value == "" {
		return nil
	}
	if seconds, err := strconv.Atoi(value); err == nil && seconds >= 0 {
		*target = time.Duration(seconds) * time.Second
		return nil
	}
	parsed, err := time.ParseDuration(value)
	if err != nil || parsed < 0 {
		return fmt.Errorf("%s must be a non-negative duration such as 30s, got %q", key, value)
	}
	*target = parsed
	return nil
}

func resolveCacheDir(value string) (string, error) {
	if value == "" {
		base, err := os.UserCacheDir()
		if err != nil {
			return "", fmt.Errorf("LATEX_CACHE_DIR is unset and no user cache directory exists: %w", err)
		}
		value = filepath.Join(base, "sixsentences-latex")
	}
	absolute, err := filepath.Abs(value)
	if err != nil {
		return "", fmt.Errorf("LATEX_CACHE_DIR: %w", err)
	}
	return absolute, nil
}

func valueOr(value, fallback string) string {
	if value == "" {
		return fallback
	}
	return value
}
