package docker

import (
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// Container is one entry of a container list.
type Container struct {
	ID     string            `json:"Id"`
	Names  []string          `json:"Names"`
	Image  string            `json:"Image"`
	State  string            `json:"State"`
	Labels map[string]string `json:"Labels"`
}

// Name returns the container's name without the leading slash.
func (c Container) Name() string {
	if len(c.Names) == 0 {
		return ""
	}
	return strings.TrimPrefix(c.Names[0], "/")
}

// ContainerJSON is the part of an inspected container the autoscaler reads.
// Config and HostConfig stay raw, so a copy keeps every setting, including
// the ones this package does not model.
type ContainerJSON struct {
	ID              string          `json:"Id"`
	Name            string          `json:"Name"`
	Image           string          `json:"Image"`
	State           State           `json:"State"`
	Config          json.RawMessage `json:"Config"`
	HostConfig      json.RawMessage `json:"HostConfig"`
	NetworkSettings struct {
		Networks map[string]EndpointSettings `json:"Networks"`
	} `json:"NetworkSettings"`
}

// State is the run state of an inspected container.
type State struct {
	Status  string `json:"Status"`
	Running bool   `json:"Running"`
	Paused  bool   `json:"Paused"`
}

// EndpointSettings is the part of a container's network endpoint that a new
// container on the same network inherits. Addresses are left to the daemon.
type EndpointSettings struct {
	Aliases    []string          `json:"Aliases,omitempty"`
	Links      []string          `json:"Links,omitempty"`
	DriverOpts map[string]string `json:"DriverOpts,omitempty"`
	GwPriority int               `json:"GwPriority,omitempty"`
}

// CreateRequest is the body of a container create call: the fields of the
// container configuration, the host configuration and one endpoint per
// network.
type CreateRequest struct {
	Config     map[string]json.RawMessage
	HostConfig json.RawMessage
	Networks   map[string]EndpointSettings
}

// MarshalJSON lays the configuration fields out at the top level, as the
// create endpoint expects them.
func (r CreateRequest) MarshalJSON() ([]byte, error) {
	body := make(map[string]any, len(r.Config)+2)
	for key, value := range r.Config {
		body[key] = value
	}
	if len(r.HostConfig) > 0 {
		body["HostConfig"] = r.HostConfig
	}
	body["NetworkingConfig"] = map[string]any{"EndpointsConfig": r.Networks}
	return json.Marshal(body)
}

// ListContainers lists the containers that carry every given label, written
// as "key=value" or "key". With all, stopped containers are included.
func (c *Client) ListContainers(ctx context.Context, all bool, labels ...string) ([]Container, error) {
	query := url.Values{}
	if all {
		query.Set("all", "true")
	}
	if len(labels) > 0 {
		filters, err := json.Marshal(map[string][]string{"label": labels})
		if err != nil {
			return nil, err
		}
		query.Set("filters", string(filters))
	}
	var containers []Container
	if err := c.do(ctx, http.MethodGet, "/containers/json", query, nil, &containers); err != nil {
		return nil, err
	}
	return containers, nil
}

// InspectContainer returns the configuration and state of a container.
func (c *Client) InspectContainer(ctx context.Context, id string) (ContainerJSON, error) {
	var container ContainerJSON
	err := c.do(ctx, http.MethodGet, "/containers/"+url.PathEscape(id)+"/json", nil, nil, &container)
	return container, err
}

// CreateContainer creates a container named name and returns its id.
func (c *Client) CreateContainer(ctx context.Context, name string, request CreateRequest) (string, error) {
	var created struct {
		ID string `json:"Id"`
	}
	query := url.Values{"name": {name}}
	if err := c.do(ctx, http.MethodPost, "/containers/create", query, request, &created); err != nil {
		return "", err
	}
	return created.ID, nil
}

// StartContainer starts a container. A running container is not an error.
func (c *Client) StartContainer(ctx context.Context, id string) error {
	return c.do(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/start", nil, nil, nil)
}

// StopContainer sends the container its stop signal and kills it when it has
// not exited after timeout. A stopped container is not an error. The context
// must allow for the whole timeout.
func (c *Client) StopContainer(ctx context.Context, id string, timeout time.Duration) error {
	query := url.Values{"t": {strconv.Itoa(int(timeout / time.Second))}}
	return c.do(ctx, http.MethodPost, "/containers/"+url.PathEscape(id)+"/stop", query, nil, nil)
}

// RemoveContainer removes a container with its anonymous volumes; named
// volumes and binds stay. With force, a running container is killed first.
func (c *Client) RemoveContainer(ctx context.Context, id string, force bool) error {
	query := url.Values{"v": {"true"}}
	if force {
		query.Set("force", "true")
	}
	return c.do(ctx, http.MethodDelete, "/containers/"+url.PathEscape(id), query, nil, nil)
}

// ImageID returns the id of the image a reference currently points to.
func (c *Client) ImageID(ctx context.Context, reference string) (string, error) {
	var image struct {
		ID string `json:"Id"`
	}
	err := c.do(ctx, http.MethodGet, "/images/"+escapePath(reference)+"/json", nil, nil, &image)
	return image.ID, err
}

// Stats is one sample of a container's resource usage.
type Stats struct {
	CPUStats struct {
		CPUUsage struct {
			TotalUsage  uint64   `json:"total_usage"`
			PercpuUsage []uint64 `json:"percpu_usage"`
		} `json:"cpu_usage"`
		SystemUsage uint64 `json:"system_cpu_usage"`
		OnlineCPUs  uint32 `json:"online_cpus"`
	} `json:"cpu_stats"`
	MemoryStats struct {
		Usage uint64            `json:"usage"`
		Stats map[string]uint64 `json:"stats"`
	} `json:"memory_stats"`
}

// CPUs returns the number of CPUs the sample was taken on.
func (s Stats) CPUs() uint32 {
	if s.CPUStats.OnlineCPUs > 0 {
		return s.CPUStats.OnlineCPUs
	}
	return uint32(len(s.CPUStats.CPUUsage.PercpuUsage))
}

// MemoryUsed returns the memory in use without the inactive page cache, the
// figure docker stats reports.
func (s Stats) MemoryUsed() uint64 {
	usage := s.MemoryStats.Usage
	if inactive, ok := s.MemoryStats.Stats["total_inactive_file"]; ok && inactive < usage {
		return usage - inactive
	}
	if inactive := s.MemoryStats.Stats["inactive_file"]; inactive < usage {
		return usage - inactive
	}
	return usage
}

// ContainerStats returns one sample of a container's resource usage without
// waiting for a second one, so the CPU fields count from the container's start.
func (c *Client) ContainerStats(ctx context.Context, id string) (Stats, error) {
	var stats Stats
	query := url.Values{"stream": {"false"}, "one-shot": {"true"}}
	err := c.do(ctx, http.MethodGet, "/containers/"+url.PathEscape(id)+"/stats", query, nil, &stats)
	return stats, err
}

// Info is the part of the daemon's system information the autoscaler reads.
type Info struct {
	MemTotal uint64 `json:"MemTotal"`
	NCPU     int    `json:"NCPU"`
}

// Info returns the daemon's system information.
func (c *Client) Info(ctx context.Context) (Info, error) {
	var info Info
	err := c.do(ctx, http.MethodGet, "/info", nil, nil, &info)
	return info, err
}
