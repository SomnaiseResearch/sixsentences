# Architecture

SixSentences runs as a set of small services behind one gateway. Every service
is built from the code in this repository and started with one command
(`make up`); a single machine can run all of them, and each one scales on its own.
The API services and workers are Python; the LaTeX compile service and the
optional autoscaler are Go.

```mermaid
flowchart LR
    B[Browser] --> G[Gateway<br/>Caddy]
    X[Browser Capture] --> G
    M[macOS Companion] --> G
    G -->|/| W[Web<br/>Next.js]
    G -->|/api/auth, /api/webhooks, ...| I[identity]
    G -->|/api/documents, /api/library, ...| L[library]
    G -->|/api/runs, /api/agent, /api/models, ...| R[research]
    G -->|/api/writer, /api/knowledge| WR[writing]
    G -->|/api/datasets, /api/figures, ...| D[datahub]
    G -->|/api/surveys, /api/interviews, /api/voice| S[studies]
    G -->|/api/health, /api/usage, account export| P[platform]
    I & L & R & WR & D & S & P --> DB[(PostgreSQL)]
    I & L & R & WR & D & S & P --> Q[[Job queue<br/>in PostgreSQL]]
    Q --> WC[worker-chat]
    Q --> WRS[worker-research]
    Q --> WB[worker-background]
    WB & WR -->|compile, SyncTeX| TX[latex<br/>Go + Tectonic]
```

## Services

| Deployable | Serves | Owns | Background lane |
| --- | --- | --- | --- |
| `identity` | sign-in, registration, setup, 2FA, API keys, members, webhooks, projects, device pairing | orgs, users, tokens, legal events, webhooks, projects | |
| `library` | documents, annotations, translations, enrichments, citations, shares, web sources, imports, reference connectors, Browser Capture content | documents, captures, imports, connectors, shares | documents |
| `research` | systematic review runs, protocols, screening, extraction, evidence, exports, living reviews, run chat, agent turns, Companion paper chats, model catalog, MCP | runs, protocols, decisions, extractions, reports, chat turns and messages | research, chat |
| `writing` | manuscripts, templates, sources, chat and edits, compile, collaboration, public review links, knowledge pages | writer documents and their sources, assets, snapshots, comments | compile |
| `datahub` | datasets, figures, analyses, repository connections and analyses | datasets, figures, analysis recipes, repository analyses | media |
| `studies` | surveys, interviews, voice studies, Live Companion, participant routes, the voice relay WebSocket | surveys, interviews, voice studies and sessions | media, chat, notifications |
| `platform` | health, usage estimates, the public API contract, account export and erasure | job queue, worker replicas, metering, the erasure ledger | |

All Python services are one image (`services/api`) started with a different
`SIX_SERVICE`. The route code lives in one package per service under
`services/api/src/sixsentences_server/api/<service>/`; helpers that more than one
service uses are in `api/shared/`. `research` serves both the `review` and the
`assistant` packages because quick answers and chats are runs today.

The LaTeX compile service (`services/latex`) is a separate Go program. It
compiles Writer projects with Tectonic and answers SyncTeX lookups for the
`writing` service and the compile lane, so no TeX process runs next to the
application secrets. It is internal to the backend network, keeps the Tectonic
package cache in a volume, and limits concurrent compiles; the API services do
not wait for it at startup, so a stopped LaTeX service affects compiles only.

## Request routing

The gateway table in `api/gateway.py` decides which deployable answers a request.
`deploy/community/Caddyfile` is rendered from it (`make gateway`), and the test
suite checks two things on every change: the committed Caddyfile equals the
rendered one, and each of the API's operations reaches a deployable that serves it.
Streaming responses are never buffered, and request bodies are capped at the
API's limit.

## Background work

Jobs are rows in PostgreSQL, claimed with `SKIP LOCKED` and leased with
heartbeats. Each task belongs to exactly one lane, and each worker container
serves one or more lanes:

| Worker | Lanes |
| --- | --- |
| `worker-chat` | chat (quick answers, Live Companion asks, brainstorm syntheses) |
| `worker-research` | research (systematic review runs and resumes) |
| `worker-background` | documents, compile, media, notifications |

Queued rows store the task name only, so tasks can move between services without
migrating the queue.

## Topologies

| | `services` (default) | `all-in-one` |
| --- | --- | --- |
| API containers | 7 | 1 |
| Workers | 3 | 1 |
| Memory at idle, measured on one machine | about 1.2 GB (13 containers) | about 0.3 GB (5 containers) |
| LaTeX service | 1 | 1 |
| Use it for | scaling, isolating heavy work | small machines, quick trials |

Set `COMPOSE_PROFILES=all-in-one` in `.env.selfhost` for the single-process
topology. In that mode the one API container answers to every service name on
the internal network, so the gateway configuration is the same in both modes.

## Scaling

The API services and workers scale with Compose:

```console
docker compose --env-file .env.selfhost up -d --no-recreate --scale research=3 --scale worker-research=2
```

The gateway balances each route over every running replica of its deployable.
Every route resolves the deployable's name through Docker's DNS every five
seconds (`dynamic a`), sends each request to the replica with the fewest open
connections (`least_conn`), and retries another replica for up to ten seconds
when a connection is refused, which is what a replica that is still starting or
already stopping does. Scaling therefore needs no gateway reload: in a test with
continuous requests while `library` went from one to four replicas and back to
one, all 600 requests were answered by the service. A second server would sit
behind a load balancer in front of the gateways, such as a Hetzner Cloud load
balancer; on one machine Caddy is the load balancer.

Two things keep state in one process today: the voice relay WebSocket of
`studies` (run one replica, or route a session to the same replica), and chat
turns in `research`, which run as threads of the replica that started them and are
reaped as failed if that replica stops. Cancellation already crosses processes
through the database.

### Automatic scaling

The optional `autoscaler` service (`services/autoscaler`, Go, standard library
only) adds and removes replicas of the API services and workers as their load
changes. `COMPOSE_PROFILES=services,autoscale` enables it; it scales the
`services` topology only. Every 15 seconds it reads one signal per service:

| Services | Signal | Scale up | Scale down |
| --- | --- | --- | --- |
| `identity`, `library`, `research`, `writing`, `datahub`, `platform` | CPU cores per replica, averaged over the replicas, from one-shot container statistics | above 0.75 in 2 intervals in a row | below 0.2 for 5 minutes |
| `worker-chat`, `worker-research`, `worker-background` | due and running jobs of the worker's lanes in `background_jobs`, read with `psql` inside the database container | more queued jobs than the replicas run at once (`SIX_JOBS_WORKER_CONCURRENCY`, 2 each) in 2 intervals in a row | no queued job, and the running jobs fit on one replica fewer, for 5 minutes |

A decision moves a service by one replica. Another scale-up waits 60 seconds
after the last one, another scale-down 300 seconds; a scale-up never waits for
a scale-down, because the gap between the thresholds keeps the removal of one
replica from overloading the others. Each service stays within its bounds:

| Service | Replicas | Service | Replicas |
| --- | --- | --- | --- |
| `identity` | 1 to 2 | `platform` | 1 to 2 |
| `library` | 1 to 4 | `worker-chat` | 1 to 3 |
| `research` | 1 to 4 | `worker-research` | 1 to 4 |
| `writing` | 1 to 3 | `worker-background` | 1 to 3 |
| `datahub` | 1 to 3 | | |

Before a scale-up the autoscaler compares the host's memory with what the
running containers use and adds no replica that would leave less than 1 GiB
free. Bounds, thresholds, windows, cooldowns and the reserve are environment
settings ([services/autoscaler/README.md](../services/autoscaler/README.md)).

A new replica is a copy of replica 1, created through the Docker Engine API
with the same configuration, networks, aliases and Compose labels. The gateway
sends it traffic within five seconds, `docker compose ps` lists it and
`docker compose down` removes it; `docker compose up` brings every service back
to one replica. A scale-down stops the replica with the highest number with its
stop timeout, which gives a worker up to 310 seconds to finish its jobs, and
removes it. Replica 1 is never touched, and a service without a running replica
is left alone. `backup.sh` and `restore.sh` stop the autoscaler while they stop
the application.

Never scaled:

- `studies`, because the voice relay WebSocket keeps its state in the process;
- `postgres`, `migrate`, `latex`, `web` and `proxy`, which run one container
  each, and the `api` and `worker` processes of `all-in-one`.

Scaling `research` down ends the chat turns that run as threads of the removed
replica; they are reaped as failed and can be sent again.

The autoscaler mounts the Docker socket, and access to it is control over every
container on the host, which amounts to root on the host: the autoscaler can
read the environment of every container, including the deployment's secrets,
and start containers with any configuration. Its container therefore holds no
secrets, has no egress and is attached to the internal backend network only,
runs a static image without a shell, drops every capability, forbids privilege
escalation and mounts its root file system read-only. It never logs the
configuration of other containers. Deployments that cannot accept the socket in
a container leave the profile off and scale by hand.

## Shared database, separate ownership

All services use one PostgreSQL database and one data volume. Each table has one
owning service (listed above); other services reach it through the helpers in
`api/shared`. These are the seams for separate databases later:

- account erasure and export touch every table and become a saga with one
  participant per service;
- project deletion becomes an event that each service handles;
- library becomes the only writer of documents and the blob store;
- quick answers and chats move from runs to their own conversation aggregate,
  which lets `review` and `assistant` deploy separately;
- per-service database roles and schemas replace the cross-service foreign keys.
