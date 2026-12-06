package docker

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"time"
)

// MaxExecOutput is the most output Exec keeps of each stream; the rest is
// read and discarded.
const MaxExecOutput = 1 << 20

// ExecConfig is a command to run in a container: its arguments, the user it
// runs as, the container's user when empty, and variables added to the
// container's environment.
type ExecConfig struct {
	Cmd  []string
	User string
	Env  []string
}

// ExecResult is the outcome of a command run with Exec.
type ExecResult struct {
	Stdout   []byte
	Stderr   []byte
	ExitCode int
}

// Exec runs a command in a running container and returns its output once it
// has exited.
func (c *Client) Exec(ctx context.Context, id string, exec ExecConfig) (ExecResult, error) {
	ctx, cancel := c.withTimeout(ctx)
	defer cancel()
	var created struct {
		ID string `json:"Id"`
	}
	config := map[string]any{"AttachStdout": true, "AttachStderr": true, "Cmd": exec.Cmd, "User": exec.User, "Env": exec.Env}
	if err := c.do(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/exec", nil, config, &created); err != nil {
		return ExecResult{}, err
	}
	stdout := &cappedBuffer{limit: MaxExecOutput}
	stderr := &cappedBuffer{limit: MaxExecOutput}
	if err := c.attachExec(ctx, created.ID, stdout, stderr); err != nil {
		return ExecResult{}, err
	}
	code, err := c.execExitCode(ctx, created.ID)
	if err != nil {
		return ExecResult{}, err
	}
	return ExecResult{Stdout: stdout.Bytes(), Stderr: stderr.Bytes(), ExitCode: code}, nil
}

// attachExec starts an exec instance and copies its output until it exits.
// The daemon answers an upgrade request with 101 and then streams the output
// over the raw connection; a plain request would get a body that announces a
// chunked encoding it does not use.
func (c *Client) attachExec(ctx context.Context, execID string, stdout, stderr io.Writer) error {
	path, err := c.versioned(ctx, "/exec/"+url.PathEscape(execID)+"/start")
	if err != nil {
		return err
	}
	upgrade := http.Header{"Connection": {"Upgrade"}, "Upgrade": {"tcp"}}
	start := map[string]bool{"Detach": false, "Tty": false}
	response, err := c.send(ctx, http.MethodPost, path, nil, start, upgrade)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusSwitchingProtocols {
		return fmt.Errorf("docker POST %s: expected a stream, got status %d", path, response.StatusCode)
	}
	stop := context.AfterFunc(ctx, func() { response.Body.Close() })
	defer stop()
	if err := demultiplex(response.Body, stdout, stderr); err != nil {
		if ctx.Err() != nil {
			return fmt.Errorf("docker POST %s: %w", path, ctx.Err())
		}
		return fmt.Errorf("docker POST %s: %w", path, err)
	}
	return nil
}

// execExitCode waits briefly for the daemon to record the exit code of an
// exec instance whose output has ended.
func (c *Client) execExitCode(ctx context.Context, execID string) (int, error) {
	const attempts = 40
	for attempt := 1; ; attempt++ {
		var inspect struct {
			Running  bool `json:"Running"`
			ExitCode *int `json:"ExitCode"`
		}
		if err := c.do(ctx, http.MethodGet, "/exec/"+url.PathEscape(execID)+"/json", nil, nil, &inspect); err != nil {
			return -1, err
		}
		if !inspect.Running && inspect.ExitCode != nil {
			return *inspect.ExitCode, nil
		}
		if attempt == attempts {
			return -1, fmt.Errorf("docker: exec %s did not report an exit code", execID)
		}
		select {
		case <-ctx.Done():
			return -1, ctx.Err()
		case <-time.After(25 * time.Millisecond):
		}
	}
}

// demultiplex splits the stream of a non-terminal exec into its stdout and
// stderr. Every frame starts with an 8-byte header: the stream (1 stdout,
// 2 stderr, 3 an error of the daemon) and the big-endian payload length.
func demultiplex(stream io.Reader, stdout, stderr io.Writer) error {
	var header [8]byte
	for {
		if _, err := io.ReadFull(stream, header[:]); err != nil {
			if errors.Is(err, io.EOF) {
				return nil
			}
			return fmt.Errorf("read the output stream: %w", err)
		}
		size := int64(binary.BigEndian.Uint32(header[4:]))
		var target io.Writer
		switch header[0] {
		case 0, 1:
			target = stdout
		case 2:
			target = stderr
		case 3:
			message, _ := io.ReadAll(io.LimitReader(stream, min(size, maxErrorBytes)))
			return fmt.Errorf("the daemon reported: %s", bytes.TrimSpace(message))
		default:
			return fmt.Errorf("unknown output stream %d", header[0])
		}
		if _, err := io.CopyN(target, stream, size); err != nil {
			return fmt.Errorf("read the output stream: %w", err)
		}
	}
}

// cappedBuffer keeps the first limit bytes written to it and drops the rest.
// It wraps rather than embeds its buffer, so io.Copy cannot bypass Write
// through the buffer's ReadFrom.
type cappedBuffer struct {
	buffer bytes.Buffer
	limit  int
}

func (b *cappedBuffer) Write(p []byte) (int, error) {
	if room := b.limit - b.buffer.Len(); room > 0 {
		b.buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

// Bytes returns the bytes kept so far.
func (b *cappedBuffer) Bytes() []byte { return b.buffer.Bytes() }
