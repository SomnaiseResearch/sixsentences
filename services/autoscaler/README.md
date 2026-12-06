# Autoscaler

A small Go service that adds and removes replicas of the API services and
workers of a self-hosted SixSentences deployment as their load changes. It
runs in the same Compose project as the services it scales, talks to the
Docker Engine through the mounted socket and needs no other configuration:
it finds its project through the labels of its own container.

It is optional. Enable it with `COMPOSE_PROFILES=services,autoscale`; it scales
the `services` topology only.

The service uses only the Go standard library.

## How it works

Every interval (15 seconds by default) the autoscaler:

1. Lists the containers of its Compose project and groups them by service.
   A replica is a running, paused or restarting container of the service;
   one-off containers of `docker compose run` do not count.
2. Measures the signal of each managed service (see [Signals](#signals)).
3. Decides for each service whether to add a replica, remove one or keep the
   count, one step at a time (see [Decisions](#decisions)).
4. Starts the scaling actions in the background, so that a worker that drains
   for minutes does not hold up the other services. A service is skipped
   until its action has ended.
5. Rewrites its heartbeat file, which `autoscaler healthcheck` reads, when the
   interval could list the project's containers. An autoscaler that cannot
   see Docker therefore turns unhealthy after three intervals.

A Docker error ends the interval or the action it belongs to; it is logged and
the next interval tries again. Nothing stops the loop but SIGTERM or SIGINT.
After the first signal no new action starts, actions in progress get up to
`AUTOSCALER_SHUTDOWN_TIMEOUT` to finish, and a second signal ends the process
at once. A replica whose stop request is cut off this way is still stopped by
Docker with its full grace period; the next `docker compose up` removes it.

### Adding a replica

The autoscaler inspects replica 1 of the service and creates a container with
the same configuration: image, environment, command, entrypoint, user, health
check, stop signal and timeout, labels, and the whole host configuration
(volumes and binds, tmpfs, read-only root file system, dropped capabilities,
security options, init, restart policy, log configuration and resource
limits). It joins every network replica 1 is on, with the same aliases and
gateway priority. Only what identifies a replica changes: the container is
named `<project>-<service>-<n>` with the next free number `n`, its
`com.docker.compose.container-number` label is `n`, it gets its own hostname,
and the alias that named replica 1 names the new container. The short id
alias of replica 1 is dropped.

Because the labels match, Compose treats the new container as one of its own
replicas: `docker compose ps` lists it, `docker compose down` removes it, and
`docker compose up` scales the service back to one replica (the autoscaler adds
replicas again when the load still calls for them). A new replica runs the
image replica 1 runs, even when its tag points to a newer image by then.

A container that does not start is removed again, and so is a container whose
create request lost its answer, for example to a timeout. A service whose
replica 1 publishes a fixed host port cannot run a second replica and is not
scaled up.

### Removing a replica

The autoscaler stops the running replica with the highest container number
and removes it. It never touches replica 1. The stop request gives the
container the stop timeout recorded in it: 310 seconds for the workers, set by
their `stop_grace_period`, so they finish their jobs before they exit. The API
services set none and get the daemon's default, which the daemon records when
it creates the container (one second on Docker Desktop 4.56 with Docker Engine
29.1). In that time uvicorn finishes the requests in progress and refuses new
connections, which the gateway retries on another replica.

## Signals

| Services | Signal | Overloaded | Underused |
| --- | --- | --- | --- |
| `identity`, `library`, `research`, `writing`, `datahub`, `platform` | CPU cores per replica, averaged over the replicas, since the previous interval | above 0.75 | below 0.2 |
| `worker-chat`, `worker-research`, `worker-background` | jobs of the worker's lanes in `background_jobs`: queued and due (`available_at <= now()`) and running | more queued jobs than the replicas run at once (`SIX_JOBS_WORKER_CONCURRENCY` each, 2 by default) | no queued job, and the running jobs fit on one replica fewer |

CPU comes from one-shot container statistics: the container's CPU time
divided by the host's CPU time and multiplied by the number of online CPUs,
which gives cores. A replica counts from its second interval on.

The queue is read with `psql -At` inside the project's `postgres` container
through the Docker exec API, as the `postgres` user over the local socket,
which the official image trusts. No database driver or password is involved.
Connecting and the query get five seconds each, so psql never lingers in the
database container.
`worker-chat` serves the `chat` lane, `worker-research` the `research` lane and
`worker-background` the `documents`, `compile`, `media` and `notifications`
lanes.

## Decisions

- A service scales up after its signal was overloaded in 2 consecutive
  intervals, and down after it was underused for a 5 minute window.
- Another scale-up waits 60 seconds after the last one, another scale-down
  300 seconds after the last one. A scale-up does not wait for an earlier
  scale-down: the thresholds are far enough apart that removing a replica
  cannot push the others above the scale-up threshold by itself.
- Every scaling starts both streaks over, so a scale-down after a scale-up
  always needs a full window of low load.
- Replicas stay between the service's minimum and maximum. A service outside
  its bounds moves back one step per decision.
- A service without a running replica is left alone: a service the operator
  stopped stays stopped.
- Before a scale-up the autoscaler reads the host's total memory from
  `/info` and what the running containers use from their statistics. It does
  not add a replica when less than the memory reserve (1 GiB) would remain
  after one more replica of the service, counted as the average of its
  current replicas. The guard fails closed: when the memory of a container or
  of the service's replicas cannot be read, it does not scale up.
- An interval without a reading of the signal starts both streaks over. A
  replica keeps its previous CPU sample when one read fails, so the next
  reading spans both intervals.

Default bounds:

| Service | Replicas |
| --- | --- |
| `identity` | 1 to 2 |
| `library` | 1 to 4 |
| `research` | 1 to 4 |
| `writing` | 1 to 3 |
| `datahub` | 1 to 3 |
| `platform` | 1 to 2 |
| `worker-chat` | 1 to 3 |
| `worker-research` | 1 to 4 |
| `worker-background` | 1 to 3 |

`studies` is never scaled: it keeps the state of voice relay WebSockets in its
process. Services that are not listed, such as `postgres`, `migrate`, `latex`,
`web` and `proxy`, are never touched.

## Logs

The autoscaler writes JSON lines to standard error. Every decision that scales,
or that differs in kind (`code`) from the service's previous decision, is
logged at info level; repeated decisions are logged at debug level.

```json
{"time":"2026-12-06T12:06:39.331Z","level":"INFO","msg":"decision","service":"worker-research","signal":"queue","queued":150,"running":0,"current":1,"desired":2,"action":"up","code":"overloaded","reason":"150 jobs queued, more than 2 per replica for 2 intervals"}
{"time":"2026-12-06T12:06:39.661Z","level":"INFO","msg":"scaled up","service":"worker-research","container":"six-worker-research-2","replicas":2,"duration":"329ms"}
```

CPU services log `cpu_cores_per_replica` instead of `queued` and `running`.
The codes are `not-running`, `no-signal`, `below-minimum`, `above-maximum`,
`steady`, `rising`, `overloaded`, `at-maximum`, `up-cooldown`, `falling`,
`underused`, `at-minimum`, `down-cooldown` and `memory-guard`; a refusal by the
memory guard is logged as a warning.

The autoscaler never logs the configuration of other containers. Their
environment holds the deployment's secrets, so values from it are also
removed from error messages of the daemon.

## Configuration

Empty or unset variables keep their defaults. Durations accept `45s`, `5m` or
whole seconds, up to a week; counts and replica bounds go up to 1000.

| Variable | Default | Meaning |
| --- | --- | --- |
| `AUTOSCALER_REPLICAS` | the table above | Bounds as `service=min-max` entries separated by commas, for example `research=1-6,worker-research=2-8`. Listed services replace their defaults; `min` is at least 1. `service=1-1` turns scaling off for one service. |
| `AUTOSCALER_INTERVAL` | `15s` | Time between two decisions, at least one second. |
| `AUTOSCALER_CPU_UP_THRESHOLD` | `0.75` | CPU cores per replica above which a CPU service is overloaded. |
| `AUTOSCALER_CPU_DOWN_THRESHOLD` | `0.2` | CPU cores per replica below which a CPU service is underused. At most half of the up threshold, so that removing a replica cannot push the others above it. |
| `SIX_JOBS_WORKER_CONCURRENCY` | `2` | Jobs one worker replica runs at once, as in the workers. |
| `AUTOSCALER_UP_INTERVALS` | `2` | Consecutive overloaded intervals before a scale-up. |
| `AUTOSCALER_DOWN_WINDOW` | `5m` | How long a service must be underused before a scale-down. |
| `AUTOSCALER_UP_COOLDOWN` | `60s` | Minimum time between two scale-ups of a service. |
| `AUTOSCALER_DOWN_COOLDOWN` | `300s` | Minimum time between two scale-downs of a service. |
| `AUTOSCALER_MEMORY_RESERVE` | `1GiB` | Memory that must remain free after a scale-up. Accepts bytes or `KiB`, `MiB`, `GiB` and `TiB`. |
| `AUTOSCALER_LOG_LEVEL` | `info` | `debug`, `info`, `warn` or `error`. |
| `AUTOSCALER_SHUTDOWN_TIMEOUT` | `30s` | How long SIGTERM waits for scaling actions in progress. |
| `AUTOSCALER_DOCKER_SOCKET` | `/var/run/docker.sock` | Docker Engine socket. |
| `AUTOSCALER_HEARTBEAT_FILE` | `/tmp/autoscaler-heartbeat` | File the loop rewrites after every interval. |
| `AUTOSCALER_PROJECT` | the label of its own container | Compose project, for running the binary outside a container. |

In the Compose stack, the operator sets the policy in `.env.selfhost` with the
`SIX_` prefix, for example `SIX_AUTOSCALER_REPLICAS=research=1-6`;
`SIX_WORKER_CONCURRENCY` is shared with the workers. An invalid value stops the
autoscaler at startup with a message that names the variable.

The client speaks Docker Engine API 1.44 (Docker Engine 25) to 1.52 and uses
the daemon's version within that range. Gateway priorities need API 1.48
(Docker Engine 28), which `gw_priority` in `compose.yaml` needs as well.

## Security notes

Access to the Docker socket is control over every container on the host and
amounts to root on the host. The autoscaler can read the configuration of
every container, including the secrets in their environment, and start
containers with any configuration. To keep that power narrow, the container:

- holds no application secret and has no network egress: it is attached to
  the internal backend network only and needs no network at all for its work;
- runs from a static distroless image without shell or package manager, as
  root because the socket belongs to root, but without any capability, with
  `no-new-privileges` and a read-only root file system;
- only creates copies of replica 1 of the services it manages and only stops
  and removes their other replicas, never replica 1;
- never logs the configuration of other containers.

Mounting the socket read-only does not restrict the API, so Compose does not
pretend it does. Deployments that cannot accept the socket in a container
leave the `autoscale` profile off and scale by hand with
`docker compose up --scale`.

## Running

The Compose service runs it:

```console
COMPOSE_PROFILES=services,autoscale  # in .env.selfhost
docker compose --env-file .env.selfhost up --detach --wait
docker compose --env-file .env.selfhost logs --follow autoscaler
```

On its own, against a running project:

```sh
docker build --tag sixsentences-community-autoscaler:local services/autoscaler
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges:true \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -e AUTOSCALER_PROJECT=sixsentences-community \
  sixsentences-community-autoscaler:local
```

`autoscaler healthcheck` exits non-zero when the heartbeat file is older than
three intervals; the image's `HEALTHCHECK` runs it.

Stop the autoscaler before maintenance that stops services by hand, so that it
does not add replicas in the meantime. `deploy/community/backup.sh` and
`restore.sh` do this on their own.

Removing `autoscale` from `COMPOSE_PROFILES` does not stop a running
autoscaler: `docker compose up` leaves containers of an inactive profile alone.
Stop it first:

```console
docker compose --env-file .env.selfhost --profile autoscale stop autoscaler
```

## Tests

```sh
cd services/autoscaler
gofmt -l .
go vet ./...
go test -race ./...
```

The decision logic is a pure function with table tests for the thresholds,
the streaks, both cooldowns, the bounds and the memory guard. The Docker
client and the control loop run against a fake Docker Engine on a unix socket
in a temporary directory (`internal/dockertest`): version negotiation,
container listing, inspection, creation, start, stop and removal, one-shot
statistics, and exec with the multiplexed output stream. The loop tests cover
scaling workers on a queue backlog and API services on CPU, the copy of
replica 1, the choice of the replica to remove, the memory guard and its
failing closed, services that are excluded or stopped, Docker errors and their
retry, containers left by a lost create answer, scrubbing of secrets from
errors, project discovery, logging, the heartbeat and shutdown. CI runs them,
builds the image and scans it in the `Autoscaler service (Go)` job.
