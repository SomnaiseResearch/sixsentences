# Build from this directory:
#   docker build --tag sixsentences-community-latex:local services/latex
FROM --platform=$BUILDPLATFORM golang:1.26.11-trixie@sha256:9d04cecbc3a5e9781700b86e19d52cb120f13a4bd201f5efb35de29e4c25ba1d AS build

ARG TARGETOS
ARG TARGETARCH
WORKDIR /src
COPY go.mod ./
COPY cmd ./cmd
COPY internal ./internal
RUN CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
    go build -trimpath -ldflags="-s -w" -o /out/latex-service ./cmd/latex-service

# texlive-binaries supplies the standalone `synctex` command, which links only
# against libsynctex2, zlib and libc. Taking just that command keeps Perl, ICU
# and the X11 libraries of the full package out of the runtime image.
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS synctex

RUN apt-get update \
    && apt-get install -y --no-install-recommends texlive-binaries \
    && command -v synctex >/dev/null

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

ARG TARGETARCH
ARG TECTONIC_VERSION=0.15.0
ARG TECTONIC_SHA256_AMD64=dfb82876f2986862996e564fa507a9e576e0c1e3bee63c2c1bd677c2543e6407
ARG TECTONIC_SHA256_ARM64=1f59f9fb8eb65e8ba18658fc9016767e7d3e12488ded8b8fffa34254e51ce42c

ENV LATEX_ADDR=:8080 \
    LATEX_CACHE_DIR=/cache

COPY --from=synctex /usr/bin/synctex /usr/bin/synctex

# The engine is version- and digest-pinned for both architectures, exactly as
# in the API image. ca-certificates serves Tectonic bundle downloads and
# fontconfig gives the engine the same font configuration as the API image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl fontconfig libsynctex2 \
    && case "$TARGETARCH" in \
         amd64) tectonic_arch="x86_64"; tectonic_sha="$TECTONIC_SHA256_AMD64" ;; \
         arm64) tectonic_arch="aarch64"; tectonic_sha="$TECTONIC_SHA256_ARM64" ;; \
         *) echo "unsupported Tectonic target architecture: $TARGETARCH" >&2; exit 1 ;; \
       esac \
    && tectonic_archive="/tmp/tectonic-${TECTONIC_VERSION}.tar.gz" \
    && curl --fail --silent --show-error --location \
         "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40${TECTONIC_VERSION}/tectonic-${TECTONIC_VERSION}-${tectonic_arch}-unknown-linux-musl.tar.gz" \
         --output "$tectonic_archive" \
    && echo "$tectonic_sha  $tectonic_archive" | sha256sum --check --strict \
    && tar -xzf "$tectonic_archive" -C /usr/local/bin tectonic \
    && tectonic --version >/dev/null \
    && synctex help >/dev/null \
    && apt-get purge -y curl \
    && apt-get autoremove -y \
    && find /var/lib/apt/lists -mindepth 1 -delete \
    && rm -f "$tectonic_archive"

RUN useradd --uid 10001 --user-group --home-dir /nonexistent --no-create-home \
        --shell /usr/sbin/nologin latex \
    && mkdir -p /cache \
    && chown latex:latex /cache \
    && chmod 0700 /cache

COPY --from=build /out/latex-service /usr/local/bin/latex-service

USER latex
VOLUME ["/cache"]
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["/usr/local/bin/latex-service", "healthcheck"]
ENTRYPOINT ["/usr/local/bin/latex-service"]
