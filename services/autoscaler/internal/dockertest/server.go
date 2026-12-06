// Package dockertest runs a fake Docker Engine on a unix socket for tests. It
// keeps containers in memory and answers the endpoints the autoscaler uses
// with the daemon's status codes and response shapes.
package dockertest

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
)

// Container is a container of the fake daemon. Inspect returns Config and
// HostConfig as they are, with Labels and ImageRef in place of their
// counterparts in Config. The CPU and memory fields feed the statistics, and
// StopTimeouts records the t parameter of every stop request.
type Container struct {
	ID         string
	Name       string
	ImageRef   string
	ImageID    string
	State      string
	Labels     map[string]string
	Config     map[string]any
	HostConfig map[string]any
	Networks   map[string]Endpoint

	CPUUsage     uint64
	SystemUsage  uint64
	OnlineCPUs   uint32
	MemoryUsage  uint64
	InactiveFile uint64

	StopTimeouts []int
}

// Endpoint is a network endpoint of a fake container.
type Endpoint struct {
	Aliases    []string          `json:"Aliases"`
	Links      []string          `json:"Links"`
	DriverOpts map[string]string `json:"DriverOpts"`
	GwPriority int               `json:"GwPriority"`
}

// Request is one request the fake daemon received.
type Request struct {
	Method  string
	Path    string
	Pattern string
	Version string
	Query   url.Values
	Header  http.Header
	Body    []byte
}

// Exec is a command a client ran in a container.
type Exec struct {
	User string
	Env  []string
	Cmd  []string
}

// ExecFunc answers an exec instance with its output and exit code.
type ExecFunc func(container *Container, exec Exec) (stdout, stderr string, exitCode int)

type failure struct {
	status  int
	message string
	after   bool
}

type execInstance struct {
	container *Container
	exec      Exec
	exitCode  int
	done      bool
}

// Server is a fake Docker Engine listening on the unix socket at Socket.
type Server struct {
	Socket string

	mu         sync.Mutex
	apiVersion string
	minVersion string
	memTotal   uint64
	containers []*Container
	images     map[string]string
	execs      map[string]*execInstance
	exec       ExecFunc
	failures   map[string]failure
	requests   []Request
	stopHook   func(*Container)
	hooks      map[string]func()
	sequence   int
}

var versionPrefix = regexp.MustCompile(`^/v([0-9]+\.[0-9]+)(/.*)$`)

// New starts a fake daemon that speaks API 1.52 and stops it when the test ends.
func New(t testing.TB) *Server {
	t.Helper()
	server := &Server{
		apiVersion: "1.52",
		minVersion: "1.44",
		memTotal:   16 << 30,
		images:     map[string]string{},
		execs:      map[string]*execInstance{},
		failures:   map[string]failure{},
		hooks:      map[string]func(){},
	}
	server.Socket = Serve(t, server.handler())
	return server
}

// Serve serves handler on a new unix socket until the test ends and returns
// the socket's path. The path stays short enough for every platform.
func Serve(t testing.TB, handler http.Handler) string {
	t.Helper()
	directory, err := os.MkdirTemp("", "dkr")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(directory) })
	socket := filepath.Join(directory, "docker.sock")
	listener, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	server := httptest.NewUnstartedServer(handler)
	server.Listener = listener
	server.Start()
	t.Cleanup(server.Close)
	return socket
}

// SetVersion sets the newest and the oldest API version the daemon speaks.
func (s *Server) SetVersion(newest, oldest string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.apiVersion, s.minVersion = newest, oldest
}

// SetMemTotal sets the host memory /info reports.
func (s *Server) SetMemTotal(bytes uint64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.memTotal = bytes
}

// SetImage makes reference resolve to the image id.
func (s *Server) SetImage(reference, id string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.images[reference] = id
}

// SetExec sets the function that answers exec instances.
func (s *Server) SetExec(exec ExecFunc) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.exec = exec
}

// SetStopHook sets a function that runs, without the server's lock, before a
// container is stopped; a test can block in it to hold a stop in flight.
func (s *Server) SetStopHook(hook func(*Container)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.stopHook = hook
}

// OnRequest runs hook, without the server's lock, whenever a request routed
// to pattern arrives, before it is answered.
func (s *Server) OnRequest(pattern string, hook func()) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.hooks[pattern] = hook
}

// Fail makes every request routed to pattern, such as
// "POST /containers/{id}/start", fail with status and message. A zero status
// removes the failure.
func (s *Server) Fail(pattern string, status int, message string) {
	s.fail(pattern, failure{status: status, message: message})
}

// FailAfter is Fail for a daemon that carries out the request but answers
// with an error, as a client sees it when its request times out.
func (s *Server) FailAfter(pattern string, status int, message string) {
	s.fail(pattern, failure{status: status, message: message, after: true})
}

func (s *Server) fail(pattern string, f failure) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if f.status == 0 {
		delete(s.failures, pattern)
		return
	}
	s.failures[pattern] = f
}

// Add adds a container and returns it. Missing ids and states are filled in.
func (s *Server) Add(container *Container) *Container {
	s.mu.Lock()
	defer s.mu.Unlock()
	if container.ID == "" {
		container.ID = s.newID()
	}
	if container.State == "" {
		container.State = "running"
	}
	if container.Config == nil {
		container.Config = map[string]any{}
	}
	if container.HostConfig == nil {
		container.HostConfig = map[string]any{}
	}
	if container.ImageID == "" {
		container.ImageID = "sha256:" + strings.Repeat("0", 64)
	}
	if container.ImageRef != "" {
		if _, ok := s.images[container.ImageRef]; !ok {
			s.images[container.ImageRef] = container.ImageID
		}
	}
	s.images[container.ImageID] = container.ImageID
	s.containers = append(s.containers, container)
	return container
}

// Update runs change on a container with the server locked.
func (s *Server) Update(name string, change func(*Container)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if container := s.find(name); container != nil {
		change(container)
	}
}

// Get returns a copy of the container with this name or id, or nil.
func (s *Server) Get(name string) *Container {
	s.mu.Lock()
	defer s.mu.Unlock()
	container := s.find(name)
	if container == nil {
		return nil
	}
	clone := *container
	clone.StopTimeouts = slices.Clone(container.StopTimeouts)
	return &clone
}

// Names returns the names of all containers in creation order.
func (s *Server) Names() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	names := make([]string, 0, len(s.containers))
	for _, container := range s.containers {
		names = append(names, container.Name)
	}
	return names
}

// Requests returns the requests received so far.
func (s *Server) Requests() []Request {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slices.Clone(s.requests)
}

// Count returns how many requests were routed to pattern.
func (s *Server) Count(pattern string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	count := 0
	for _, request := range s.requests {
		if request.Pattern == pattern {
			count++
		}
	}
	return count
}

// newID returns a 64-digit hexadecimal id whose 12-digit prefix, the short
// id the daemon uses as hostname and alias, differs between containers.
func (s *Server) newID() string {
	s.sequence++
	sum := sha256.Sum256([]byte(strconv.Itoa(s.sequence)))
	return hex.EncodeToString(sum[:])
}

// find resolves a name, an id or an unambiguous id prefix, as the daemon does.
func (s *Server) find(name string) *Container {
	name = strings.TrimPrefix(name, "/")
	var match *Container
	for _, container := range s.containers {
		if container.ID == name || container.Name == name {
			return container
		}
		if len(name) >= 4 && strings.HasPrefix(container.ID, name) {
			if match != nil {
				return nil
			}
			match = container
		}
	}
	return match
}

func (s *Server) handler() http.Handler {
	api := http.NewServeMux()
	s.route(api, "GET /containers/json", s.list)
	s.route(api, "GET /containers/{id}/json", s.inspect)
	s.route(api, "POST /containers/create", s.create)
	s.route(api, "POST /containers/{id}/start", s.start)
	s.route(api, "POST /containers/{id}/stop", s.stop)
	s.route(api, "DELETE /containers/{id}", s.remove)
	s.route(api, "GET /containers/{id}/stats", s.stats)
	s.route(api, "POST /containers/{id}/exec", s.createExec)
	s.route(api, "POST /exec/{id}/start", s.startExec)
	s.route(api, "GET /exec/{id}/json", s.inspectExec)
	s.route(api, "GET /images/{name...}", s.inspectImage)
	s.route(api, "GET /info", s.info)
	unversioned := http.NewServeMux()
	s.route(unversioned, "GET /version", s.version)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		match := versionPrefix.FindStringSubmatch(r.URL.Path)
		if match == nil {
			unversioned.ServeHTTP(w, r)
			return
		}
		s.mu.Lock()
		supported := compare(match[1], s.minVersion) >= 0 && compare(match[1], s.apiVersion) <= 0
		s.mu.Unlock()
		if !supported {
			writeError(w, http.StatusBadRequest, "client version "+match[1]+" is not supported")
			return
		}
		r.Header.Set("X-Api-Version", match[1])
		r.URL.Path = match[2]
		api.ServeHTTP(w, r)
	})
}

// route registers handler for pattern, records each request and applies the
// failures set with Fail.
func (s *Server) route(mux *http.ServeMux, pattern string, handler http.HandlerFunc) {
	mux.HandleFunc(pattern, func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		r.Body = io.NopCloser(bytes.NewReader(body))
		s.mu.Lock()
		s.requests = append(s.requests, Request{
			Method:  r.Method,
			Path:    r.URL.Path,
			Pattern: pattern,
			Version: r.Header.Get("X-Api-Version"),
			Query:   r.URL.Query(),
			Header:  r.Header.Clone(),
			Body:    body,
		})
		failed, ok := s.failures[pattern]
		hook := s.hooks[pattern]
		s.mu.Unlock()
		if hook != nil {
			hook()
		}
		if ok && failed.after {
			handler(httptest.NewRecorder(), r)
		}
		if ok {
			writeError(w, failed.status, failed.message)
			return
		}
		handler(w, r)
	})
}

func (s *Server) version(w http.ResponseWriter, _ *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]string{
		"Version":       "29.1.3",
		"ApiVersion":    s.apiVersion,
		"MinAPIVersion": s.minVersion,
	})
}

func (s *Server) list(w http.ResponseWriter, r *http.Request) {
	var filters map[string][]string
	if raw := r.URL.Query().Get("filters"); raw != "" {
		if err := json.Unmarshal([]byte(raw), &filters); err != nil {
			writeError(w, http.StatusBadRequest, "invalid filters")
			return
		}
	}
	all := r.URL.Query().Get("all") == "true" || r.URL.Query().Get("all") == "1"
	s.mu.Lock()
	defer s.mu.Unlock()
	entries := []map[string]any{}
	for _, container := range s.containers {
		if !all && !running(container.State) {
			continue
		}
		if !hasLabels(container.Labels, filters["label"]) {
			continue
		}
		entries = append(entries, map[string]any{
			"Id":     container.ID,
			"Names":  []string{"/" + container.Name},
			"Image":  container.ImageRef,
			"State":  container.State,
			"Labels": container.Labels,
		})
	}
	writeJSON(w, http.StatusOK, entries)
}

func (s *Server) inspect(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	container := s.find(r.PathValue("id"))
	if container == nil {
		writeError(w, http.StatusNotFound, "No such container: "+r.PathValue("id"))
		return
	}
	config := maps.Clone(container.Config)
	config["Labels"] = container.Labels
	config["Image"] = container.ImageRef
	if _, ok := config["Hostname"]; !ok {
		config["Hostname"] = container.ID[:12]
	}
	networks := map[string]any{}
	for name, endpoint := range container.Networks {
		networks[name] = map[string]any{
			"Aliases":    endpoint.Aliases,
			"Links":      endpoint.Links,
			"DriverOpts": endpoint.DriverOpts,
			"GwPriority": endpoint.GwPriority,
			"DNSNames":   append(slices.Clone(endpoint.Aliases), container.ID[:12]),
			"MacAddress": "02:42:ac:11:00:02",
			"IPAddress":  "172.18.0.2",
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"Id":    container.ID,
		"Name":  "/" + container.Name,
		"Image": container.ImageID,
		"State": map[string]any{
			"Status":  container.State,
			"Running": running(container.State),
			"Paused":  container.State == "paused",
		},
		"Config":          config,
		"HostConfig":      container.HostConfig,
		"NetworkSettings": map[string]any{"Networks": networks},
	})
}

func (s *Server) create(w http.ResponseWriter, r *http.Request) {
	var body map[string]json.RawMessage
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeError(w, http.StatusBadRequest, "invalid JSON: "+err.Error())
		return
	}
	var host map[string]any
	var networking struct {
		EndpointsConfig map[string]Endpoint `json:"EndpointsConfig"`
	}
	var labels map[string]string
	var image string
	decodeErr := json.Unmarshal(body["HostConfig"], &host)
	if raw, ok := body["NetworkingConfig"]; ok {
		decodeErr = firstError(decodeErr, json.Unmarshal(raw, &networking))
	}
	decodeErr = firstError(decodeErr, json.Unmarshal(body["Labels"], &labels), json.Unmarshal(body["Image"], &image))
	if decodeErr != nil {
		writeError(w, http.StatusBadRequest, "invalid container configuration: "+decodeErr.Error())
		return
	}
	config := map[string]any{}
	for key, raw := range body {
		if key == "HostConfig" || key == "NetworkingConfig" {
			continue
		}
		var value any
		_ = json.Unmarshal(raw, &value)
		config[key] = value
	}
	name := r.URL.Query().Get("name")
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.find(name) != nil {
		writeError(w, http.StatusConflict, fmt.Sprintf("Conflict. The container name %q is already in use.", "/"+name))
		return
	}
	imageID, ok := s.images[image]
	if !ok {
		writeError(w, http.StatusNotFound, "No such image: "+image)
		return
	}
	container := &Container{
		ID:         s.newID(),
		Name:       name,
		ImageRef:   image,
		ImageID:    imageID,
		State:      "created",
		Labels:     labels,
		Config:     config,
		HostConfig: host,
		Networks:   networking.EndpointsConfig,
	}
	delete(container.Config, "Labels")
	delete(container.Config, "Image")
	s.containers = append(s.containers, container)
	writeJSON(w, http.StatusCreated, map[string]any{"Id": container.ID, "Warnings": []string{}})
}

func (s *Server) start(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	container := s.find(r.PathValue("id"))
	switch {
	case container == nil:
		writeError(w, http.StatusNotFound, "No such container: "+r.PathValue("id"))
	case running(container.State):
		w.WriteHeader(http.StatusNotModified)
	default:
		container.State = "running"
		w.WriteHeader(http.StatusNoContent)
	}
}

func (s *Server) stop(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	container := s.find(r.PathValue("id"))
	hook := s.stopHook
	s.mu.Unlock()
	if container == nil {
		writeError(w, http.StatusNotFound, "No such container: "+r.PathValue("id"))
		return
	}
	if hook != nil {
		hook(container)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if timeout, err := strconv.Atoi(r.URL.Query().Get("t")); err == nil {
		container.StopTimeouts = append(container.StopTimeouts, timeout)
	}
	if !running(container.State) {
		w.WriteHeader(http.StatusNotModified)
		return
	}
	container.State = "exited"
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) remove(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	container := s.find(r.PathValue("id"))
	if container == nil {
		writeError(w, http.StatusNotFound, "No such container: "+r.PathValue("id"))
		return
	}
	if running(container.State) && r.URL.Query().Get("force") != "true" {
		writeError(w, http.StatusConflict, "You cannot remove a running container "+container.ID+". Stop the container before attempting removal or force remove")
		return
	}
	s.containers = slices.DeleteFunc(s.containers, func(c *Container) bool { return c == container })
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) stats(w http.ResponseWriter, r *http.Request) {
	if r.URL.Query().Get("stream") != "false" {
		writeError(w, http.StatusBadRequest, "the fake daemon only serves single samples")
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	container := s.find(r.PathValue("id"))
	if container == nil {
		writeError(w, http.StatusNotFound, "No such container: "+r.PathValue("id"))
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"cpu_stats": map[string]any{
			"cpu_usage":        map[string]any{"total_usage": container.CPUUsage},
			"system_cpu_usage": container.SystemUsage,
			"online_cpus":      container.OnlineCPUs,
		},
		"precpu_stats": map[string]any{"cpu_usage": map[string]any{"total_usage": 0}},
		"memory_stats": map[string]any{
			"usage": container.MemoryUsage,
			"stats": map[string]uint64{"inactive_file": container.InactiveFile},
		},
	})
}

func (s *Server) createExec(w http.ResponseWriter, r *http.Request) {
	var config Exec
	if err := json.NewDecoder(r.Body).Decode(&config); err != nil || len(config.Cmd) == 0 {
		writeError(w, http.StatusBadRequest, "No exec command specified")
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	container := s.find(r.PathValue("id"))
	if container == nil {
		writeError(w, http.StatusNotFound, "No such container: "+r.PathValue("id"))
		return
	}
	if container.State != "running" {
		writeError(w, http.StatusConflict, "container "+container.ID+" is not running")
		return
	}
	id := s.newID()
	s.execs[id] = &execInstance{container: container, exec: config}
	writeJSON(w, http.StatusCreated, map[string]string{"Id": id})
}

// startExec answers like the daemon: an upgrade request switches protocols
// and receives the multiplexed output on the raw connection.
func (s *Server) startExec(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	instance, ok := s.execs[r.PathValue("id")]
	exec := s.exec
	s.mu.Unlock()
	if !ok {
		writeError(w, http.StatusNotFound, "No such exec instance: "+r.PathValue("id"))
		return
	}
	if r.Header.Get("Upgrade") != "tcp" {
		writeError(w, http.StatusBadRequest, "the fake daemon only streams to upgrade requests")
		return
	}
	var stdout, stderr string
	code := 0
	if exec != nil {
		stdout, stderr, code = exec(instance.container, instance.exec)
	}
	connection, buffered, err := http.NewResponseController(w).Hijack()
	if err != nil {
		writeError(w, http.StatusInternalServerError, err.Error())
		return
	}
	defer connection.Close()
	writeUpgrade(buffered)
	writeFrame(buffered, 1, stdout)
	writeFrame(buffered, 2, stderr)
	_ = buffered.Flush()
	s.mu.Lock()
	instance.exitCode, instance.done = code, true
	s.mu.Unlock()
}

func (s *Server) inspectExec(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	instance, ok := s.execs[r.PathValue("id")]
	if !ok {
		writeError(w, http.StatusNotFound, "No such exec instance: "+r.PathValue("id"))
		return
	}
	answer := map[string]any{"Running": !instance.done, "ExitCode": nil}
	if instance.done {
		answer["ExitCode"] = instance.exitCode
	}
	writeJSON(w, http.StatusOK, answer)
}

func (s *Server) inspectImage(w http.ResponseWriter, r *http.Request) {
	name, ok := strings.CutSuffix(r.PathValue("name"), "/json")
	if !ok {
		http.NotFound(w, r)
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	id, ok := s.images[name]
	if !ok {
		writeError(w, http.StatusNotFound, "No such image: "+name)
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"Id": id})
}

func (s *Server) info(w http.ResponseWriter, _ *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	writeJSON(w, http.StatusOK, map[string]any{"MemTotal": s.memTotal, "NCPU": 8})
}

// writeFrame writes one frame of a multiplexed exec stream.
func writeFrame(w io.Writer, stream byte, payload string) {
	if payload == "" {
		return
	}
	header := [8]byte{stream}
	binary.BigEndian.PutUint32(header[4:], uint32(len(payload)))
	_, _ = w.Write(header[:])
	_, _ = io.WriteString(w, payload)
}

func writeUpgrade(w *bufio.ReadWriter) {
	_, _ = io.WriteString(w, "HTTP/1.1 101 UPGRADED\r\n"+
		"Content-Type: application/vnd.docker.multiplexed-stream\r\n"+
		"Connection: Upgrade\r\n"+
		"Upgrade: tcp\r\n\r\n")
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"message": message})
}

func running(state string) bool {
	return state == "running" || state == "paused" || state == "restarting"
}

func hasLabels(labels map[string]string, filters []string) bool {
	for _, filter := range filters {
		key, value, withValue := strings.Cut(filter, "=")
		actual, ok := labels[key]
		if !ok || (withValue && actual != value) {
			return false
		}
	}
	return true
}

func compare(a, b string) int {
	aMajor, aMinor, _ := strings.Cut(a, ".")
	bMajor, bMinor, _ := strings.Cut(b, ".")
	if a, b := atoi(aMajor), atoi(bMajor); a != b {
		return a - b
	}
	return atoi(aMinor) - atoi(bMinor)
}

func atoi(value string) int {
	n, _ := strconv.Atoi(value)
	return n
}

func firstError(errs ...error) error {
	for _, err := range errs {
		if err != nil {
			return err
		}
	}
	return nil
}
