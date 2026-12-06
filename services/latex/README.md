# LaTeX compile service

A small Go service that compiles Writer projects with
[Tectonic](https://tectonic-typesetting.github.io/) and answers SyncTeX
lookups over HTTP. The API and the worker send it the project tree they
prepared and get back the PDF, the SyncTeX data and the engine log.

Running the engine here instead of inside the API and worker processes keeps
untrusted documents away from the application: the container holds no
application secrets, the engine receives an allowlisted environment, and
compilation capacity is bounded and scaled independently of the API.

The service uses only the Go standard library.

## How it works

1. `POST /v1/compile` validates the project, then waits for a compile slot
   (at most `LATEX_MAX_CONCURRENT` run at once).
2. The files are written into a fresh private scratch directory with an
   unguessable name, through `os.Root`, so no path can leave it.
3. Tectonic runs as `tectonic --untrusted --keep-intermediates --synctex
   main.tex` in its own process group, with `XDG_CACHE_HOME` and
   `TECTONIC_CACHE_DIR` pointing at the persistent cache.
4. On success the PDF is returned together with the SyncTeX data, in which the
   absolute scratch directory has been removed from every input record, so
   later lookups work in any directory.
5. The scratch directory is deleted. A timeout, a `DELETE` request, a client
   that disconnects or a shutdown stops the whole process group: SIGTERM
   first, SIGKILL two seconds later.

At startup the service compiles a small document in the background
(`LATEX_WARMUP`), so that the first user compilation does not wait for the
Tectonic bundle download. The warm-up holds one compile slot while it runs.
Readiness does not wait for it.

## API

All bodies are JSON. Binary fields are standard base64 with padding.
Unknown fields and trailing data are rejected.

### `GET /healthz`

Liveness. Always `200 {"status":"ok"}` while the process serves requests.

### `GET /readyz`

`200 {"status":"ready"}` when the engine binary is installed and the cache
directory accepts new files, otherwise `503 {"error":"not_ready",...}`. The
container health check (`latex-service healthcheck`) calls this endpoint.

### `POST /v1/compile`

```json
{
  "id": "4f1c2b0e9d8a4c5b8e7f6a5b4c3d2e1f",
  "files": [
    {"path": "main.tex", "data": "XGRvY3VtZW50Y2xhc3N7YXJ0aWNsZX0..."},
    {"path": "figures/plot.png", "data": "iVBORw0KGgo..."}
  ],
  "timeout_seconds": 300,
  "synctex": true
}
```

- `id` identifies the compilation for cancellation: 1 to 128 letters,
  digits, `.`, `_` or `-`. A random id is used when it is empty.
- `files` must contain `main.tex`. Paths are clean, relative and
  slash-separated: no `..`, `.` or empty segments, no leading `/`, no
  backslash, no NUL or other control characters.
- `timeout_seconds` defaults to 300 and accepts 1 to 900.
- `synctex` defaults to `true`.

Every response has the same shape:

```json
{
  "ok": true,
  "pdf": "JVBERi0xLjcK...",
  "synctex": "H4sIAAAAAAAA...",
  "log": "note: Running TeX ...",
  "exit_code": 0,
  "duration_ms": 734,
  "error": ""
}
```

`pdf` and `synctex` are `null` unless the compilation succeeded.
`exit_code` is `null` when the engine did not exit on its own. `log` is the
engine's standard output, a newline and its standard error; each stream keeps
its first and last 2 MiB.

| Status | `error` | Meaning |
| --- | --- | --- |
| 200 | `""` | Compiled; `ok` is `true`. |
| 200 | `failed` | The engine failed or wrote no PDF; see `log`. |
| 200 | `timeout` | `timeout_seconds` elapsed; the process group was stopped. |
| 200 | `cancelled` | Cancelled by `DELETE`, by the client disconnecting or by shutdown. |
| 200 | `engine_missing` | The Tectonic binary is not installed. |
| 400 | `invalid_project` | Malformed request or project; `log` says why. |
| 409 | `invalid_project` | A compilation with this `id` is already queued or running. |
| 413 | `invalid_project` | The body exceeds 160 MiB. |
| 503 | `busy` | No compile slot became free within `LATEX_QUEUE_TIMEOUT`; retry after the `Retry-After` seconds. |
| 500 | `failed` | The service itself failed, for example a full scratch file system. |

### `DELETE /v1/compile/{id}`

Cancels a queued or running compilation: `204` when one was found, `404`
otherwise. The original `POST` then answers with `error: "cancelled"`. A
`DELETE` that arrives before the service has read the `POST` body answers
`404`; clients retry until their `POST` ends.

### `POST /v1/synctex/forward`

Maps a source location to the first PDF rectangle rendered from it.

```json
{"pdf": "...", "synctex": "...", "path": "chapters/intro.tex", "line": 12, "column": 1}
```

Answers `200 {"result": {"page": 2, "x": 72.0, "y": 140.5, "width": 343.7, "height": 9.0}}`,
or `200 {"result": null}` when there is no mapping. `line` and `column` below
1 are treated as 1; `column` defaults to 1.

### `POST /v1/synctex/inverse`

Maps a PDF coordinate in big points back to a source location.

```json
{"pdf": "...", "synctex": "...", "page": 2, "x": 72.0, "y": 140.5}
```

Answers `200 {"result": {"path": "chapters/intro.tex", "line": 12, "column": -1}}`
or `200 {"result": null}`. An input that ends in `main.tex` is reported as
`main.tex`, as the API always did.

SyncTeX errors use `{"error": "...", "message": "..."}`: `400
invalid_request`, `503 synctex_missing` when the `synctex` utility is not
installed, `503 busy` when no lookup slot became free in time, and `500
internal` otherwise. Lookups have their own slots, so long compilations never
delay them, and each lookup is limited to 10 seconds.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `LATEX_ADDR` | `:8080` | Listen address. |
| `LATEX_CACHE_DIR` | user cache directory, `/cache` in the image | Persistent Tectonic cache, used as `XDG_CACHE_HOME` and `TECTONIC_CACHE_DIR`. |
| `LATEX_MAX_CONCURRENT` | number of CPUs | Simultaneous compilations, and separately simultaneous SyncTeX lookups. |
| `LATEX_QUEUE_TIMEOUT` | `30s` | Longest wait for a free slot before `503`. Accepts `45s`, `2m` or whole seconds. |
| `LATEX_SHUTDOWN_TIMEOUT` | `20s` | How long running requests may finish after SIGTERM before they are cancelled. |
| `LATEX_WARMUP` | `true` | Compile a small document at startup to fill the cache. |
| `LATEX_ENGINE` | `tectonic` | Tectonic executable. |
| `LATEX_SYNCTEX` | `synctex` | SyncTeX command line utility. |

The API and the worker use the service when `SIX_LATEX_SERVICE_URL` is set,
for example `http://latex:8080` in the Compose stack. Without it they compile
in their own process as before.

## Limits

- Request body: 160 MiB, the same limit as the API.
- Project: at most 1000 files and 100 MiB of decoded content, so the base64
  body stays below the request limit. Paths are at most 512 bytes.
- Compilation: 1 to 900 seconds, 300 by default.
- Engine log: the first and last 2 MiB of each output stream.
- Memory: a request holds its decoded project until the compilation ends.
  Budget roughly three times the largest expected project per concurrent
  compilation, and size the `/tmp` file system for the scratch directories.

## Security notes

The service compiles untrusted documents. It runs as an unprivileged user in a
read-only container without capabilities, passes the engine only `PATH`,
`HOME`, locale, certificate and proxy variables plus the cache location, and
runs Tectonic with `--untrusted`, so shell escape stays disabled.

TeX can still read any file the service user can read, including through
`/proc`. Concurrent compilations share that user, so a document could in
principle read the files of another compilation that runs at the same time.
The container holds no application data or secrets, and scratch directories
are removed after each compilation. Deployments that need strict isolation
between concurrent documents should set `LATEX_MAX_CONCURRENT=1` and scale
out with more containers instead.

## Running

```sh
docker build --tag sixsentences-community-latex:local services/latex
docker run --rm --init --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges:true \
  -v latex-cache:/cache -p 127.0.0.1:8080:8080 \
  sixsentences-community-latex:local
```

`--init` reaps stopped engine processes; the Compose service sets `init: true`.
Give `docker stop` more time than `LATEX_SHUTDOWN_TIMEOUT`, for example
`docker stop -t 30`.

To compile a document by hand:

```sh
main=$(printf '%s' '\documentclass{article}\begin{document}Hello.\end{document}' | base64 | tr -d '\n')
curl -s http://127.0.0.1:8080/v1/compile \
  -H 'Content-Type: application/json' \
  -d "{\"files\":[{\"path\":\"main.tex\",\"data\":\"$main\"}]}" \
  | python3 -c 'import base64, json, sys; r = json.load(sys.stdin); r["ok"] and open("out.pdf", "wb").write(base64.b64decode(r["pdf"])); print(r["error"] or "ok")'
```

## Tests

```sh
cd services/latex
go vet ./...
go test -race ./...
```

The tests replace Tectonic and `synctex` with small shell scripts in a
temporary directory, so they need only a POSIX shell, `gzip` and `sleep`.
They cover successful and failing compilations, timeouts, cancellation by
`DELETE` and by context including the whole process group, path traversal,
project limits, the concurrency limit and its `503`, SyncTeX path
normalization and both lookups, readiness, warm-up and shutdown on SIGTERM.
Run them with `go test -race ./...` in this directory. CI runs them, builds the
image and scans it in the `LaTeX compile service (Go)` job.
