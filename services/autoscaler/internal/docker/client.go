// Package docker is a small client for the Docker Engine API, spoken over the
// daemon's unix socket. It covers what the autoscaler needs: listing,
// inspecting, creating, starting, stopping and removing containers, one-shot
// statistics, host information and running a command in a container.
package docker

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

// API versions the client speaks. It uses the daemon's version, capped at
// MaxAPIVersion, and refuses daemons older than MinAPIVersion, the first
// version that connects a new container to several networks at once.
const (
	MaxAPIVersion = "1.52"
	MinAPIVersion = "1.44"
)

const (
	defaultTimeout = 30 * time.Second
	maxBodyBytes   = 32 << 20
	maxErrorBytes  = 64 << 10
)

// Client talks to one Docker daemon. It is safe for concurrent use.
type Client struct {
	http    *http.Client
	timeout time.Duration

	mu      sync.Mutex
	version string
}

// New returns a client for the daemon listening on the unix socket at socket.
// Requests without a deadline of their own time out after 30 seconds.
func New(socket string) *Client {
	transport := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			var dialer net.Dialer
			return dialer.DialContext(ctx, "unix", socket)
		},
		MaxIdleConnsPerHost: 4,
		IdleConnTimeout:     30 * time.Second,
		DisableCompression:  true,
	}
	return &Client{http: &http.Client{Transport: transport}, timeout: defaultTimeout}
}

// Error is an error answer of the daemon.
type Error struct {
	Method  string
	Path    string
	Status  int
	Message string
}

func (e *Error) Error() string {
	return fmt.Sprintf("docker %s %s: %s (status %d)", e.Method, e.Path, e.Message, e.Status)
}

// IsNotFound reports whether err is a 404 answer of the daemon.
func IsNotFound(err error) bool { return status(err) == http.StatusNotFound }

// IsConflict reports whether err is a 409 answer of the daemon, for example
// for a container name that is already in use.
func IsConflict(err error) bool { return status(err) == http.StatusConflict }

// IsClientError reports whether err is a 4xx answer of the daemon, which
// means the daemon refused the request and changed nothing.
func IsClientError(err error) bool {
	code := status(err)
	return code >= http.StatusBadRequest && code < http.StatusInternalServerError
}

func status(err error) int {
	var apiErr *Error
	if errors.As(err, &apiErr) {
		return apiErr.Status
	}
	return 0
}

// Version returns the API version used for requests. The first call asks the
// daemon; a failed negotiation is retried on the next call.
func (c *Client) Version(ctx context.Context) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.version != "" {
		return c.version, nil
	}
	var daemon struct {
		APIVersion    string `json:"ApiVersion"`
		MinAPIVersion string `json:"MinAPIVersion"`
	}
	if err := c.request(ctx, http.MethodGet, "/version", nil, nil, &daemon); err != nil {
		return "", err
	}
	version, err := negotiate(daemon.APIVersion, daemon.MinAPIVersion)
	if err != nil {
		return "", err
	}
	c.version = version
	return version, nil
}

// negotiate picks the newest version both sides speak.
func negotiate(daemon, daemonMin string) (string, error) {
	if _, _, ok := parseVersion(daemon); !ok {
		return "", fmt.Errorf("docker: the daemon reported an unreadable API version %q", daemon)
	}
	version := daemon
	if compareVersions(version, MaxAPIVersion) > 0 {
		version = MaxAPIVersion
	}
	if compareVersions(version, MinAPIVersion) < 0 {
		return "", fmt.Errorf("docker: the daemon speaks API %s; the autoscaler needs %s (Docker Engine 25) or newer", daemon, MinAPIVersion)
	}
	if _, _, ok := parseVersion(daemonMin); ok && compareVersions(version, daemonMin) < 0 {
		return "", fmt.Errorf("docker: the daemon requires API %s or newer; the autoscaler speaks up to %s", daemonMin, MaxAPIVersion)
	}
	return version, nil
}

func parseVersion(version string) (int, int, bool) {
	majorText, minorText, found := strings.Cut(version, ".")
	major, majorErr := strconv.Atoi(majorText)
	minor, minorErr := strconv.Atoi(minorText)
	if !found || majorErr != nil || minorErr != nil || major < 0 || minor < 0 {
		return 0, 0, false
	}
	return major, minor, true
}

// compareVersions compares two versions that parseVersion accepts.
func compareVersions(a, b string) int {
	aMajor, aMinor, _ := parseVersion(a)
	bMajor, bMinor, _ := parseVersion(b)
	if aMajor != bMajor {
		return aMajor - bMajor
	}
	return aMinor - bMinor
}

// do sends a request to the versioned API path p and decodes a JSON answer
// into out unless out is nil.
func (c *Client) do(ctx context.Context, method, p string, query url.Values, in, out any) error {
	path, err := c.versioned(ctx, p)
	if err != nil {
		return err
	}
	return c.request(ctx, method, path, query, in, out)
}

func (c *Client) versioned(ctx context.Context, p string) (string, error) {
	version, err := c.Version(ctx)
	if err != nil {
		return "", err
	}
	return "/v" + version + p, nil
}

// withTimeout applies the default timeout to a context without a deadline.
func (c *Client) withTimeout(ctx context.Context) (context.Context, context.CancelFunc) {
	if _, ok := ctx.Deadline(); ok {
		return context.WithCancel(ctx)
	}
	return context.WithTimeout(ctx, c.timeout)
}

func (c *Client) request(ctx context.Context, method, path string, query url.Values, in, out any) error {
	ctx, cancel := c.withTimeout(ctx)
	defer cancel()
	response, err := c.send(ctx, method, path, query, in, nil)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	body := io.LimitReader(response.Body, maxBodyBytes)
	if out == nil || response.StatusCode == http.StatusNoContent || response.StatusCode == http.StatusNotModified {
		_, _ = io.Copy(io.Discard, body)
		return nil
	}
	if err := json.NewDecoder(body).Decode(out); err != nil {
		return fmt.Errorf("docker %s %s: decode the answer: %w", method, path, err)
	}
	_, _ = io.Copy(io.Discard, body)
	return nil
}

// send performs one request and turns answers of 400 and above into *Error.
func (c *Client) send(ctx context.Context, method, path string, query url.Values, in any, header http.Header) (*http.Response, error) {
	var body io.Reader
	if in != nil {
		data, err := json.Marshal(in)
		if err != nil {
			return nil, fmt.Errorf("docker %s %s: encode the request: %w", method, path, err)
		}
		body = bytes.NewReader(data)
	}
	target := "http://docker" + path
	if len(query) > 0 {
		target += "?" + query.Encode()
	}
	request, err := http.NewRequestWithContext(ctx, method, target, body)
	if err != nil {
		return nil, fmt.Errorf("docker %s %s: %w", method, path, err)
	}
	if in != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	for key, values := range header {
		request.Header[key] = values
	}
	response, err := c.http.Do(request)
	if err != nil {
		return nil, fmt.Errorf("docker %s %s: %w", method, path, err)
	}
	if response.StatusCode >= http.StatusBadRequest {
		defer response.Body.Close()
		return nil, readError(method, path, response)
	}
	return response, nil
}

func readError(method, path string, response *http.Response) error {
	data, _ := io.ReadAll(io.LimitReader(response.Body, maxErrorBytes))
	message := strings.TrimSpace(string(data))
	var answer struct {
		Message string `json:"message"`
	}
	if json.Unmarshal(data, &answer) == nil && answer.Message != "" {
		message = answer.Message
	}
	if message == "" {
		message = http.StatusText(response.StatusCode)
	}
	return &Error{Method: method, Path: path, Status: response.StatusCode, Message: message}
}

// escapePath escapes every segment of an identifier that may contain slashes,
// such as an image reference.
func escapePath(value string) string {
	segments := strings.Split(value, "/")
	for i, segment := range segments {
		segments[i] = url.PathEscape(segment)
	}
	return strings.Join(segments, "/")
}
