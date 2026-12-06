# Build from this directory:
#   docker build --tag sixsentences-community-autoscaler:local services/autoscaler
FROM --platform=$BUILDPLATFORM golang:1.26.11-trixie@sha256:9d04cecbc3a5e9781700b86e19d52cb120f13a4bd201f5efb35de29e4c25ba1d AS build

ARG TARGETOS
ARG TARGETARCH
WORKDIR /src
COPY go.mod ./
COPY cmd ./cmd
COPY internal ./internal
RUN CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
    go build -trimpath -ldflags="-s -w" -o /out/autoscaler ./cmd/autoscaler

# The static distroless base holds no shell and no package manager. It keeps
# its root user on purpose: the autoscaler must open the Docker socket, which
# belongs to root. Compose drops every capability, forbids privilege
# escalation and mounts the root file system read-only with a tmpfs on /tmp
# for the heartbeat.
FROM gcr.io/distroless/static-debian13:latest@sha256:4c2cd1dee442c9a99924a378c7c126fac8fef14771579ef567c3f2bdd7a5122a

ENV AUTOSCALER_HEARTBEAT_FILE=/tmp/autoscaler-heartbeat

COPY --from=build /out/autoscaler /usr/local/bin/autoscaler

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["/usr/local/bin/autoscaler", "healthcheck"]
ENTRYPOINT ["/usr/local/bin/autoscaler"]
