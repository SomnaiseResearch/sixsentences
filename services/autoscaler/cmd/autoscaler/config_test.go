package main

import (
	"log/slog"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/policy"
	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/scaler"
)

func env(values map[string]string) func(string) string {
	return func(key string) string { return values[key] }
}

func TestLoadConfigDefaults(t *testing.T) {
	cfg, err := loadConfig(env(nil))
	if err != nil {
		t.Fatal(err)
	}
	want := config{
		Socket:          "/var/run/docker.sock",
		Heartbeat:       "/tmp/autoscaler-heartbeat",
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
		Services: scaler.DefaultServices(),
	}
	if !reflect.DeepEqual(cfg, want) {
		t.Fatalf("config = %+v, want %+v", cfg, want)
	}
	if got := describe(cfg.Services); got != "identity=1-2,library=1-4,research=1-4,writing=1-3,datahub=1-3,platform=1-2,worker-chat=1-3,worker-research=1-4,worker-background=1-3" {
		t.Fatalf("default bounds = %s", got)
	}
}

func TestLoadConfigOverrides(t *testing.T) {
	cfg, err := loadConfig(env(map[string]string{
		"AUTOSCALER_DOCKER_SOCKET":      "/run/docker.sock",
		"AUTOSCALER_PROJECT":            "six",
		"AUTOSCALER_HEARTBEAT_FILE":     "/run/beat",
		"AUTOSCALER_INTERVAL":           "5",
		"AUTOSCALER_SHUTDOWN_TIMEOUT":   "1m",
		"AUTOSCALER_DOWN_WINDOW":        "90s",
		"AUTOSCALER_UP_COOLDOWN":        "20s",
		"AUTOSCALER_DOWN_COOLDOWN":      "0",
		"AUTOSCALER_CPU_UP_THRESHOLD":   "0.3",
		"AUTOSCALER_CPU_DOWN_THRESHOLD": "0.05",
		"AUTOSCALER_UP_INTERVALS":       "3",
		"SIX_JOBS_WORKER_CONCURRENCY":   "4",
		"AUTOSCALER_MEMORY_RESERVE":     "512MiB",
		"AUTOSCALER_LOG_LEVEL":          "debug",
		"AUTOSCALER_REPLICAS":           " research = 2-6 , worker-research=1-8",
	}))
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Socket != "/run/docker.sock" || cfg.Project != "six" || cfg.Heartbeat != "/run/beat" {
		t.Errorf("paths = %+v", cfg)
	}
	if cfg.Interval != 5*time.Second || cfg.ShutdownTimeout != time.Minute || cfg.MemoryReserve != 512<<20 || cfg.LogLevel != slog.LevelDebug {
		t.Errorf("loop = %+v", cfg)
	}
	wantRules := policy.Rules{CPUUp: 0.3, CPUDown: 0.05, Concurrency: 4, UpIntervals: 3, DownWindow: 90 * time.Second, UpCooldown: 20 * time.Second}
	if cfg.Rules != wantRules {
		t.Errorf("rules = %+v, want %+v", cfg.Rules, wantRules)
	}
	if got := describe(cfg.Services); got != "identity=1-2,library=1-4,research=2-6,writing=1-3,datahub=1-3,platform=1-2,worker-chat=1-3,worker-research=1-8,worker-background=1-3" {
		t.Errorf("bounds = %s", got)
	}
	if scaler.DefaultServices()[2].Max != 4 {
		t.Fatal("the overrides changed the defaults")
	}
}

func TestLoadConfigRejectsInvalidValues(t *testing.T) {
	tests := []struct {
		key, value, mention string
	}{
		{"AUTOSCALER_INTERVAL", "500ms", "between 1s and"},
		{"AUTOSCALER_INTERVAL", "often", "AUTOSCALER_INTERVAL"},
		{"AUTOSCALER_DOWN_WINDOW", "-1m", "AUTOSCALER_DOWN_WINDOW"},
		{"AUTOSCALER_UP_COOLDOWN", "soon", "AUTOSCALER_UP_COOLDOWN"},
		{"AUTOSCALER_DOWN_COOLDOWN", "-5", "AUTOSCALER_DOWN_COOLDOWN"},
		{"AUTOSCALER_SHUTDOWN_TIMEOUT", "never", "AUTOSCALER_SHUTDOWN_TIMEOUT"},
		{"AUTOSCALER_CPU_UP_THRESHOLD", "high", "AUTOSCALER_CPU_UP_THRESHOLD"},
		{"AUTOSCALER_CPU_UP_THRESHOLD", "NaN", "AUTOSCALER_CPU_UP_THRESHOLD"},
		{"AUTOSCALER_CPU_UP_THRESHOLD", "0", "must be above 0"},
		{"AUTOSCALER_CPU_DOWN_THRESHOLD", "-0.1", "AUTOSCALER_CPU_DOWN_THRESHOLD"},
		{"AUTOSCALER_CPU_DOWN_THRESHOLD", "0.75", "must be at most half of AUTOSCALER_CPU_UP_THRESHOLD"},
		{"AUTOSCALER_CPU_DOWN_THRESHOLD", "0.38", "must be at most half of AUTOSCALER_CPU_UP_THRESHOLD"},
		{"AUTOSCALER_UP_INTERVALS", "0", "AUTOSCALER_UP_INTERVALS"},
		{"AUTOSCALER_UP_INTERVALS", "1001", "from 1 to 1000"},
		{"SIX_JOBS_WORKER_CONCURRENCY", "9223372036854775807", "from 1 to 1000"},
		{"AUTOSCALER_INTERVAL", "9223372036854775807", "between 1s and 168h0m0s"},
		{"AUTOSCALER_DOWN_WINDOW", "9223372036", "AUTOSCALER_DOWN_WINDOW"},
		{"AUTOSCALER_UP_COOLDOWN", "200h", "AUTOSCALER_UP_COOLDOWN"},
		{"SIX_JOBS_WORKER_CONCURRENCY", "two", "SIX_JOBS_WORKER_CONCURRENCY"},
		{"AUTOSCALER_MEMORY_RESERVE", "1.5GiB", "AUTOSCALER_MEMORY_RESERVE"},
		{"AUTOSCALER_MEMORY_RESERVE", "2PB", "AUTOSCALER_MEMORY_RESERVE"},
		{"AUTOSCALER_MEMORY_RESERVE", "99999999999999999999", "AUTOSCALER_MEMORY_RESERVE"},
		{"AUTOSCALER_MEMORY_RESERVE", "99999999999TiB", "AUTOSCALER_MEMORY_RESERVE"},
		{"AUTOSCALER_LOG_LEVEL", "verbose", "AUTOSCALER_LOG_LEVEL"},
		{"AUTOSCALER_REPLICAS", "studies=1-2", "studies is never scaled: it keeps the state of voice relay WebSockets"},
		{"AUTOSCALER_REPLICAS", "latex=1-3", `unknown service "latex"; the autoscaler manages identity, library`},
		{"AUTOSCALER_REPLICAS", "library", "is not service=min-max"},
		{"AUTOSCALER_REPLICAS", "library=4", "is not service=min-max"},
		{"AUTOSCALER_REPLICAS", "library=a-b", "is not service=min-max"},
		{"AUTOSCALER_REPLICAS", "library=0-2", "needs 1 <= min <= max"},
		{"AUTOSCALER_REPLICAS", "library=3-2", "needs 1 <= min <= max"},
		{"AUTOSCALER_REPLICAS", "library=1-1001", "needs 1 <= min <= max <= 1000"},
		{"AUTOSCALER_REPLICAS", "library=1-2,library=1-3", "library is listed twice"},
	}
	for _, tt := range tests {
		t.Run(tt.key+"="+tt.value, func(t *testing.T) {
			_, err := loadConfig(env(map[string]string{tt.key: tt.value}))
			if err == nil || !strings.Contains(err.Error(), tt.mention) {
				t.Fatalf("error = %v, want one mentioning %q", err, tt.mention)
			}
		})
	}
}

func TestCPUThresholdsKeepAGap(t *testing.T) {
	for _, tt := range []struct {
		up, down string
		ok       bool
	}{
		{"0.75", "0.2", true},
		{"0.4", "0.2", true},
		{"0.4", "0.21", false},
		{"0.2", "0.05", true},
		{"0.2", "0", true},
	} {
		_, err := loadConfig(env(map[string]string{"AUTOSCALER_CPU_UP_THRESHOLD": tt.up, "AUTOSCALER_CPU_DOWN_THRESHOLD": tt.down}))
		if (err == nil) != tt.ok {
			t.Errorf("up %s, down %s: error %v", tt.up, tt.down, err)
		}
	}
}

func TestLoadConfigReportsEveryError(t *testing.T) {
	_, err := loadConfig(env(map[string]string{
		"AUTOSCALER_INTERVAL":     "x",
		"AUTOSCALER_UP_INTERVALS": "y",
		"AUTOSCALER_REPLICAS":     "studies=1-2,nothing=1-2",
	}))
	if err == nil {
		t.Fatal("no error")
	}
	for _, part := range []string{"AUTOSCALER_INTERVAL", "AUTOSCALER_UP_INTERVALS", "studies is never scaled", `unknown service "nothing"`} {
		if !strings.Contains(err.Error(), part) {
			t.Errorf("error %q does not mention %q", err, part)
		}
	}
}

func TestParseBytes(t *testing.T) {
	tests := map[string]uint64{
		"1073741824": 1 << 30,
		"1GiB":       1 << 30,
		"1gib":       1 << 30,
		"2g":         2 << 30,
		"512MiB":     512 << 20,
		"512 MiB":    512 << 20,
		"64KiB":      64 << 10,
		"1TiB":       1 << 40,
		"100b":       100,
	}
	for value, want := range tests {
		var got uint64
		if err := parseBytes(env(map[string]string{"K": value}), "K", &got); err != nil || got != want {
			t.Errorf("parseBytes(%q) = %d, %v; want %d", value, got, err, want)
		}
	}
	unchanged := uint64(7)
	if err := parseBytes(env(nil), "K", &unchanged); err != nil || unchanged != 7 {
		t.Fatalf("an unset variable changed the value to %d, %v", unchanged, err)
	}
}
