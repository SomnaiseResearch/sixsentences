package scaler

import (
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/SomnaiseResearch/sixsentences/services/autoscaler/internal/docker"
)

// The labels Compose sets on the containers it manages.
const (
	labelProject = "com.docker.compose.project"
	labelService = "com.docker.compose.service"
	labelNumber  = "com.docker.compose.container-number"
	labelOneOff  = "com.docker.compose.oneoff"
	labelReplace = "com.docker.compose.replace"
)

// Limits of scaling actions. A container without a stop timeout of its own
// gets the daemon's ten seconds, a stop request may take stopMargin longer
// than the grace period it asks for, cleaning up after a failed create may
// take discardTimeout, and environment values shorter than minSecretLength are
// not scrubbed from errors.
const (
	defaultStopTimeout = 10 * time.Second
	stopMargin         = 30 * time.Second
	discardTimeout     = 30 * time.Second
	minSecretLength    = 6
)

// replica is a container of a Compose service.
type replica struct {
	id     string
	name   string
	number int
	state  string
	oneOff bool
}

// active reports whether the replica runs or is about to: running, paused
// and restarting containers, but no one-off containers of docker compose run.
func (r replica) active() bool {
	return !r.oneOff && (r.state == "running" || r.state == "paused" || r.state == "restarting")
}

// groupReplicas sorts the containers of a project by service and container
// number.
func groupReplicas(containers []docker.Container) map[string][]replica {
	groups := map[string][]replica{}
	for _, container := range containers {
		service := container.Labels[labelService]
		if service == "" {
			continue
		}
		number, err := strconv.Atoi(container.Labels[labelNumber])
		if err != nil {
			number = 0
		}
		groups[service] = append(groups[service], replica{
			id:     container.ID,
			name:   container.Name(),
			number: number,
			state:  container.State,
			oneOff: strings.EqualFold(container.Labels[labelOneOff], "true"),
		})
	}
	for _, replicas := range groups {
		slices.SortFunc(replicas, func(a, b replica) int { return cmp.Compare(a.number, b.number) })
	}
	return groups
}

func activeReplicas(replicas []replica) []replica {
	var result []replica
	for _, r := range replicas {
		if r.active() {
			result = append(result, r)
		}
	}
	return result
}

// scaleUp adds the next replica of service as a copy of replica 1 and returns
// the new container's name.
func (s *Scaler) scaleUp(ctx context.Context, service string, replicas []replica) (string, error) {
	index := slices.IndexFunc(replicas, func(r replica) bool { return r.number == 1 && !r.oneOff })
	if index < 0 {
		return "", fmt.Errorf("replica 1 of %s does not exist", service)
	}
	source, err := s.docker.InspectContainer(ctx, replicas[index].id)
	if err != nil {
		return "", err
	}
	number := 1
	for _, r := range replicas {
		number = max(number, r.number+1)
	}
	name := fmt.Sprintf("%s-%s-%d", s.project, service, number)
	request, secrets, err := cloneRequest(source, name, number)
	if err != nil {
		return "", err
	}
	if image := s.image(ctx, service, source, request); image != "" {
		request.Config["Image"], _ = json.Marshal(image)
	}
	id, err := s.docker.CreateContainer(ctx, name, request)
	if err != nil {
		if !docker.IsClientError(err) {
			s.discard(service, name)
		}
		return "", scrub(err, secrets)
	}
	if err := s.docker.StartContainer(ctx, id); err != nil {
		if removeErr := s.docker.RemoveContainer(ctx, id, true); removeErr != nil {
			s.log.Error("remove a replica that did not start", "service", service, "container", name, "error", scrub(removeErr, secrets).Error())
		}
		return "", scrub(err, secrets)
	}
	return name, nil
}

// discard removes the container a create request may have left behind when
// its answer was lost, for example after a timeout. Only a container that was
// created and never started is removed.
func (s *Scaler) discard(service, name string) {
	ctx, cancel := context.WithTimeout(context.Background(), discardTimeout)
	defer cancel()
	info, err := s.docker.InspectContainer(ctx, name)
	if err != nil || info.State.Status != "created" {
		return
	}
	if err := s.docker.RemoveContainer(ctx, info.ID, true); err != nil {
		s.log.Error("remove a replica whose creation failed", "service", service, "container", name, "error", err.Error())
	}
}

// image returns the image id for a new replica when the reference replica 1
// was created from points to another image by now, for example after a pull,
// and "" when the reference still names replica 1's image. Replicas of one
// service therefore always run the same image.
func (s *Scaler) image(ctx context.Context, service string, source docker.ContainerJSON, request docker.CreateRequest) string {
	var reference string
	if err := json.Unmarshal(request.Config["Image"], &reference); err != nil || reference == "" {
		return source.Image
	}
	id, err := s.docker.ImageID(ctx, reference)
	if err == nil && id == source.Image {
		return ""
	}
	if err != nil {
		s.log.Warn("resolve the image of replica 1; the new replica uses its image id", "service", service, "image", reference, "error", err.Error())
	} else {
		s.log.Warn("the image reference of replica 1 points to another image now; the new replica uses replica 1's image", "service", service, "image", reference)
	}
	return source.Image
}

// cloneRequest builds the create request for replica number of the service
// whose replica 1 is source, named name. The copy keeps source's whole
// configuration and host configuration and its endpoints on every network
// with their aliases and gateway priority. It changes only what identifies
// a replica: the container number label, the hostname Docker derived from
// source's id and the alias that names source. It also returns the values of
// source's environment, so that errors can be scrubbed of them. A service
// that publishes fixed host ports cannot run a second replica and is refused.
func cloneRequest(source docker.ContainerJSON, name string, number int) (docker.CreateRequest, []string, error) {
	var config map[string]json.RawMessage
	if err := json.Unmarshal(source.Config, &config); err != nil {
		return docker.CreateRequest{}, nil, fmt.Errorf("read the configuration of %s: %w", source.Name, err)
	}
	var host struct {
		PortBindings map[string][]struct {
			HostPort string `json:"HostPort"`
		} `json:"PortBindings"`
	}
	if len(source.HostConfig) > 0 {
		if err := json.Unmarshal(source.HostConfig, &host); err != nil {
			return docker.CreateRequest{}, nil, fmt.Errorf("read the host configuration of %s: %w", source.Name, err)
		}
	}
	for port, bindings := range host.PortBindings {
		for _, binding := range bindings {
			if binding.HostPort != "" {
				return docker.CreateRequest{}, nil, fmt.Errorf("%s publishes %s on host port %s, which a second replica cannot bind", strings.TrimPrefix(source.Name, "/"), port, binding.HostPort)
			}
		}
	}
	var fields struct {
		Hostname string            `json:"Hostname"`
		Env      []string          `json:"Env"`
		Labels   map[string]string `json:"Labels"`
	}
	if err := json.Unmarshal(source.Config, &fields); err != nil {
		return docker.CreateRequest{}, nil, fmt.Errorf("read the configuration of %s: %w", source.Name, err)
	}
	shortID := source.ID[:min(12, len(source.ID))]
	if fields.Hostname == shortID {
		delete(config, "Hostname")
	}
	delete(config, "MacAddress")
	labels := maps.Clone(fields.Labels)
	if labels == nil {
		labels = map[string]string{}
	}
	labels[labelNumber] = strconv.Itoa(number)
	delete(labels, labelReplace)
	encoded, err := json.Marshal(labels)
	if err != nil {
		return docker.CreateRequest{}, nil, err
	}
	config["Labels"] = encoded

	sourceName := strings.TrimPrefix(source.Name, "/")
	networks := make(map[string]docker.EndpointSettings, len(source.NetworkSettings.Networks))
	for network, endpoint := range source.NetworkSettings.Networks {
		aliases := make([]string, 0, len(endpoint.Aliases))
		for _, alias := range endpoint.Aliases {
			switch alias {
			case shortID:
				continue
			case sourceName:
				alias = name
			}
			aliases = append(aliases, alias)
		}
		endpoint.Aliases = aliases
		networks[network] = endpoint
	}
	request := docker.CreateRequest{Config: config, HostConfig: source.HostConfig, Networks: networks}
	return request, environmentValues(fields.Env), nil
}

// environmentValues returns the values of KEY=value entries that are long
// enough to be secrets, longest first.
func environmentValues(env []string) []string {
	var values []string
	for _, entry := range env {
		if _, value, ok := strings.Cut(entry, "="); ok && len(value) >= minSecretLength {
			values = append(values, value)
		}
	}
	slices.SortFunc(values, func(a, b string) int { return cmp.Compare(len(b), len(a)) })
	return values
}

// scrubbedError is an error whose message had secrets removed.
type scrubbedError struct {
	message string
	err     error
}

func (e *scrubbedError) Error() string { return e.message }

func (e *scrubbedError) Unwrap() error { return e.err }

// scrub replaces every secret in err's message. Daemon errors about a
// container configuration must not carry its environment into the logs.
func scrub(err error, secrets []string) error {
	if err == nil {
		return nil
	}
	message := err.Error()
	for _, secret := range secrets {
		message = strings.ReplaceAll(message, secret, "[redacted]")
	}
	if message == err.Error() {
		return err
	}
	return &scrubbedError{message: message, err: err}
}

// scaleDown stops and removes the running replica of service with the
// highest container number and returns its name. Replica 1 is never chosen.
// The replica gets its own stop timeout, which Compose sets from
// stop_grace_period, to finish its work.
func (s *Scaler) scaleDown(ctx context.Context, service string, replicas []replica) (string, error) {
	var victim *replica
	for i := range replicas {
		r := &replicas[i]
		if r.number > 1 && !r.oneOff && r.state == "running" && (victim == nil || r.number > victim.number) {
			victim = r
		}
	}
	if victim == nil {
		return "", fmt.Errorf("%s has no running replica besides replica 1", service)
	}
	info, err := s.docker.InspectContainer(ctx, victim.id)
	if err != nil {
		return "", err
	}
	grace, err := stopTimeout(info)
	if err != nil {
		return "", err
	}
	s.log.Info("stopping a replica", "service", service, "container", victim.name, "grace_period", grace.String())
	stopCtx, cancel := context.WithTimeout(ctx, grace+stopMargin)
	defer cancel()
	if err := s.docker.StopContainer(stopCtx, victim.id, grace); err != nil {
		return "", err
	}
	if err := s.docker.RemoveContainer(ctx, victim.id, false); err != nil && !docker.IsNotFound(err) {
		return "", err
	}
	return victim.name, nil
}

// stopTimeout returns the grace period a container asked for at creation.
func stopTimeout(info docker.ContainerJSON) (time.Duration, error) {
	var config struct {
		StopTimeout *int `json:"StopTimeout"`
	}
	if err := json.Unmarshal(info.Config, &config); err != nil {
		return 0, fmt.Errorf("read the configuration of %s: %w", info.Name, err)
	}
	if config.StopTimeout == nil || *config.StopTimeout < 0 {
		return defaultStopTimeout, nil
	}
	return time.Duration(*config.StopTimeout) * time.Second, nil
}
