package main

import (
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func env(values map[string]string) func(string) string {
	return func(key string) string { return values[key] }
}

func TestLoadConfigDefaults(t *testing.T) {
	cfg, err := loadConfig(env(map[string]string{"LATEX_CACHE_DIR": "/var/cache/latex"}))
	if err != nil {
		t.Fatal(err)
	}
	want := config{
		Addr:            ":8080",
		CacheDir:        "/var/cache/latex",
		Engine:          "tectonic",
		Synctex:         "synctex",
		MaxConcurrent:   runtime.NumCPU(),
		QueueTimeout:    30 * time.Second,
		ShutdownTimeout: 20 * time.Second,
		Warmup:          true,
	}
	if cfg != want {
		t.Fatalf("config = %+v, want %+v", cfg, want)
	}
}

func TestLoadConfigOverrides(t *testing.T) {
	cfg, err := loadConfig(env(map[string]string{
		"LATEX_ADDR":             "127.0.0.1:9000",
		"LATEX_CACHE_DIR":        "relative/cache",
		"LATEX_ENGINE":           "/opt/tectonic",
		"LATEX_SYNCTEX":          "/opt/synctex",
		"LATEX_MAX_CONCURRENT":   "3",
		"LATEX_QUEUE_TIMEOUT":    "45",
		"LATEX_SHUTDOWN_TIMEOUT": "1m30s",
		"LATEX_WARMUP":           "false",
	}))
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Addr != "127.0.0.1:9000" || cfg.Engine != "/opt/tectonic" || cfg.Synctex != "/opt/synctex" {
		t.Errorf("addresses and binaries = %+v", cfg)
	}
	if cfg.MaxConcurrent != 3 || cfg.QueueTimeout != 45*time.Second || cfg.ShutdownTimeout != 90*time.Second || cfg.Warmup {
		t.Errorf("limits = %+v", cfg)
	}
	if !filepath.IsAbs(cfg.CacheDir) || !strings.HasSuffix(cfg.CacheDir, filepath.Join("relative", "cache")) {
		t.Errorf("cache dir %q is not the absolute form of relative/cache", cfg.CacheDir)
	}
}

func TestLoadConfigRejectsInvalidValues(t *testing.T) {
	tests := map[string]string{
		"LATEX_MAX_CONCURRENT":   "0",
		"LATEX_QUEUE_TIMEOUT":    "soon",
		"LATEX_SHUTDOWN_TIMEOUT": "-5s",
		"LATEX_WARMUP":           "sometimes",
	}
	for key, value := range tests {
		t.Run(key, func(t *testing.T) {
			_, err := loadConfig(env(map[string]string{"LATEX_CACHE_DIR": "/cache", key: value}))
			if err == nil || !strings.Contains(err.Error(), key) {
				t.Fatalf("error = %v, want one naming %s", err, key)
			}
		})
	}
}
