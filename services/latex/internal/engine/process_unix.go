//go:build unix

package engine

import (
	"context"
	"os/exec"
	"syscall"
	"time"
)

// runGroup runs cmd as the leader of a new process group that never outlives
// the call. When ctx ends first the group receives SIGTERM and, after grace,
// SIGKILL. stopped reports whether ctx ended before the command exited.
func runGroup(ctx context.Context, cmd *exec.Cmd, grace time.Duration) (stopped bool, err error) {
	if err := ctx.Err(); err != nil {
		return true, err
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = grace
	if err := cmd.Start(); err != nil {
		return false, err
	}
	group := -cmd.Process.Pid
	defer syscall.Kill(group, syscall.SIGKILL)
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err := <-done:
		return false, err
	case <-ctx.Done():
	}
	_ = syscall.Kill(group, syscall.SIGTERM)
	timer := time.NewTimer(grace)
	defer timer.Stop()
	select {
	case err := <-done:
		return true, err
	case <-timer.C:
	}
	_ = syscall.Kill(group, syscall.SIGKILL)
	return true, <-done
}
