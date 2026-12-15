#!/usr/bin/env bash
# Builds the three service images of one release, without pushing (ADR-033, point 9; #811):
#
#   scripts/build-images.sh <commit> <version> <out dir> <repository>
#
# Run in a checkout whose HEAD is <commit>, with a buildx builder that can export OCI
# (the docker-container driver: docker/setup-buildx-action makes one). <out dir> gets one OCI
# layout archive per service, `auth.tar`, `bridge.tar` and `console.tar`, each holding the
# one image manifest the build made (`--provenance=false --sbom=false`: an attestation would
# turn it into an index with another digest; the workflow attests the pushed digest instead).
# Every image carries VERSION and REVISION as build arguments and as the labels
# org.opencontainers.image.version and .revision, and the repository as .source.
#
# Prints `auth=sha256:<hex>`, `bridge=...` and `console=...` on stdout, one a line: the
# manifest digests the push keeps unchanged. Only linux/amd64, as the builds of main.
set -euo pipefail

die() {
  echo "build-images: $*" >&2
  exit 2
}

[[ $# -eq 4 ]] || die "usage: scripts/build-images.sh <commit> <version> <out dir> <repository>"
commit=$1
version=$2
out=$3
repository=$4
[[ $commit =~ ^[0-9a-f]{40}$ ]] || die "the commit is not 40 lower-case hex digits"
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "the version is not x.y.z"
[[ $repository =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "the repository ${repository:0:120} is not <owner>/<name>"

repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[[ $(git -C "$repo" rev-parse HEAD) == "$commit" ]] || die "the checkout is at $(git -C "$repo" rev-parse HEAD), not $commit"
[[ -z $(git -C "$repo" status --porcelain --untracked-files=no) ]] || die "the working tree differs from $commit"
tagged=$(sed -n 's/^ *"version": *"\([0-9.]*\)".*/\1/p' "$repo/.claude-plugin/plugin.json" | head -n 1)
[[ $tagged == "$version" ]] || die "the commit's .claude-plugin/plugin.json says ${tagged:-no version}, not $version"
[[ -L $out ]] && die "$out is a symbolic link: name the directory itself"
mkdir -p "$out"

build() {
  local name=$1 context=$2 dockerfile=$3
  docker buildx build \
    --platform linux/amd64 \
    --provenance=false --sbom=false \
    --build-arg "VERSION=$version" --build-arg "REVISION=$commit" \
    --label "org.opencontainers.image.source=https://github.com/$repository" \
    --file "$repo/$dockerfile" \
    --output "type=oci,dest=$out/$name.tar" \
    "$repo/$context" >&2
  # The layout's index names the one manifest; its digest is the image's.
  tar -xOf "$out/$name.tar" index.json | python3 -I -c '
import json
import sys

index = json.load(sys.stdin)
manifests = index["manifests"]
if len(manifests) != 1 or not manifests[0]["digest"].startswith("sha256:"):
    sys.exit("build-images: the layout holds " + str(len(manifests)) + " manifests, not one")
print("'"$name"'=" + manifests[0]["digest"])
'
}

build auth services/auth services/auth/Dockerfile
build bridge services/bridge services/bridge/Dockerfile
# The console's Dockerfile copies console/web, console/fixtures and mcp/: the repository root.
build console . console/server/Dockerfile
