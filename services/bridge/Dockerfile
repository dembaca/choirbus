# The central bridge, built as a static binary and shipped on a distroless image.
#
# The build context is services/bridge/, so the module's own go.mod is the only
# one used:
#
#   docker build -f services/bridge/Dockerfile -t choirbus-bridge services/bridge
#
# Both stages pin their base image by digest (the same ones as the login
# service's image): a tag can be moved, a digest cannot, so the image changes
# only when this file changes.

# --- build -------------------------------------------------------------------
FROM golang:1.27-bookworm@sha256:4fa7c968ba93f1635670522dbb01a2c78150443e1385746924566079f36570ea AS build

WORKDIR /src

# Copy the module first and download its dependencies before the sources, so a
# source-only change keeps the module cache layer.
COPY go.mod go.sum ./
RUN go mod download

COPY . .

# A static binary: no libc, so the runtime stage needs nothing but the file.
RUN CGO_ENABLED=0 GOOS=linux go build \
        -trimpath \
        -ldflags "-s -w" \
        -o /out/bridged ./cmd/bridged

# Mattermost's markdown parser is linked in: the licence of its module (Apache 2.0) goes along.
RUN install -D -m 0644 "$(go list -m -f '{{.Dir}}' github.com/mattermost/mattermost/server/public)/LICENSE.txt" \
        /out/licenses/mattermost-server-public-LICENSE.txt

# --- run ---------------------------------------------------------------------
# distroless/static-debian12 is a Debian root filesystem with the CA
# certificates and /etc/passwd and nothing else: no shell, no package manager,
# no libc. :nonroot runs as uid 65532.
FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab

# What the image is: the release version and the commit it was built from. publish.yml sets both
# from the signed tag (ADR-033, point 9); a build of main sets the version to ci-<short sha>.
ARG VERSION=unknown
ARG REVISION=unknown
LABEL org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

COPY --from=build /out/bridged /usr/local/bin/bridged
COPY --from=build /out/licenses /usr/share/licenses/choirbus-bridge

USER nonroot:nonroot
EXPOSE 8095

# No HEALTHCHECK: probes belong to the platform that runs the container (the
# lab's Kubernetes reads /healthz as its liveness probe). A Docker HEALTHCHECK
# would need a shell or a second mode in the binary, and the image has neither.
ENTRYPOINT ["/usr/local/bin/bridged"]
