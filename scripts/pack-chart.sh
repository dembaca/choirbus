#!/usr/bin/env bash
# Packs the Helm chart for one release (ADR-033, point 9; #811):
#
#   scripts/pack-chart.sh <commit> <version> <out dir> <repository> \
#       auth=sha256:<64 hex> bridge=sha256:<64 hex> console=sha256:<64 hex>
#
# <out dir>/choirbus-<version>.tgz is the chart of that commit (git archive, never the
# working tree) with the three images named by the digests the build job made: the
# marker `sha256:@@digest-of-<service>@@` of `values.yaml` is replaced, once each, and a
# marker left anywhere in the packed chart is an error. The chart's `version` and
# `appVersion` must be <version>, which must be the version of the commit's
# `.claude-plugin/plugin.json` (the signed tag's). The packed `Chart.yaml` also names the
# commit (`annotations`: org.opencontainers.image.revision) and the repository
# (`sources`, which `helm push` turns into org.opencontainers.image.source, the link that
# ties the package to the repository), neither of which the checkout's has.
#
# <repository> is the GitHub repository, <owner>/<name> (the workflow passes
# ${{ github.repository }}). Prints the tgz's sha256 on stdout; nothing is published here.
# Needs git, tar, python3 and helm.
set -euo pipefail

die() {
  echo "pack-chart: $*" >&2
  exit 2
}

[[ $# -eq 7 ]] || die "usage: scripts/pack-chart.sh <commit> <version> <out dir> <repository> auth=sha256:<hex> bridge=sha256:<hex> console=sha256:<hex>"
commit=$1
version=$2
out=$3
repository=$4
shift 4
[[ $commit =~ ^[0-9a-f]{40}$ ]] || die "the commit is not 40 lower-case hex digits"
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "the version is not x.y.z"
[[ $repository =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "the repository ${repository:0:120} is not <owner>/<name>"

declare -A digest=()
for pair in "$@"; do
  name=${pair%%=*}
  value=${pair#*=}
  case $name in auth | bridge | console) ;; *) die "unknown service ${name:0:40}: auth, bridge and console only" ;; esac
  [[ -z ${digest[$name]:-} ]] || die "the digest of $name is given twice"
  [[ $value =~ ^sha256:[0-9a-f]{64}$ ]] || die "the digest of $name is not sha256: and 64 lower-case hex digits"
  digest[$name]=$value
done
for name in auth bridge console; do [[ -n ${digest[$name]:-} ]] || die "no digest for $name"; done

repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
git -C "$repo" cat-file -e "${commit}^{commit}" 2>/dev/null || die "no commit $commit in $repo"
tagged=$(git -C "$repo" show "${commit}:.claude-plugin/plugin.json" |
  sed -n 's/^ *"version": *"\([0-9.]*\)".*/\1/p' | head -n 1)
[[ $tagged == "$version" ]] || die "the commit's .claude-plugin/plugin.json says ${tagged:-no version}, not $version"

[[ -L $out ]] && die "$out is a symbolic link: name the directory itself"
mkdir -p "$out"
work=$(mktemp -d "${TMPDIR:-/tmp}/pack-chart.XXXXXX")
trap 'rm -rf "$work"' EXIT
git -C "$repo" archive --format=tar "$commit" deploy/helm/choirbus | tar -x -C "$work"
chart="$work/deploy/helm/choirbus"
[[ -f $chart/Chart.yaml ]] || die "the commit has no deploy/helm/choirbus/Chart.yaml"

python3 -I - "$chart" "$commit" "$version" "$repository" \
  "auth=${digest[auth]}" "bridge=${digest[bridge]}" "console=${digest[console]}" <<'PY'
import re
import sys
from pathlib import Path

chart, commit, version, repository, *pairs = sys.argv[1:]
chart = Path(chart)


def fail(message: str) -> None:
    print(f"pack-chart: {message}", file=sys.stderr)
    sys.exit(2)


meta = (chart / "Chart.yaml").read_text()
for key in ("version", "appVersion"):
    m = re.search(rf"(?m)^{key}: *(\S+) *$", meta)
    if not m or m.group(1).strip("\"'") != version:
        fail(f"Chart.yaml's {key} is {m.group(1) if m else 'missing'}, not {version}")
for key in ("annotations", "sources"):
    if re.search(rf"(?m)^{key}:", meta):
        fail(f"Chart.yaml has its own {key}: the pack step writes them, so the checkout's has none")
meta = meta.rstrip("\n") + (
    "\nsources:\n"
    f"  - https://github.com/{repository}\n"
    "annotations:\n"
    f"  org.opencontainers.image.revision: {commit}\n"
)
(chart / "Chart.yaml").write_text(meta)

values = chart / "values.yaml"
text = values.read_text()
owner = repository.split("/")[0].lower()
for pair in pairs:
    name, value = pair.split("=", 1)
    # The images are pushed to ghcr.io/<owner>/choirbus-<service>: the chart must name those.
    if f"repository: ghcr.io/{owner}/choirbus-{name}\n" not in text:
        fail(f"values.yaml does not name ghcr.io/{owner}/choirbus-{name} as the image of {name}")
    marker = f"sha256:@@digest-of-{name}@@"
    if text.count(marker) != 1:
        fail(f"values.yaml holds the marker of {name} {text.count(marker)} times, not once")
    text = text.replace(marker, value)
values.write_text(text)

left = [str(p.relative_to(chart)) for p in chart.rglob("*") if p.is_file() and "@@digest-of-" in p.read_text(errors="replace")]
if left:
    fail("a digest marker is left in: " + ", ".join(sorted(left)))
PY

helm lint "$chart" -f "$chart/ci/lint-values.yaml" > /dev/null
helm package "$chart" --destination "$work/package" > /dev/null
file="choirbus-$version.tgz"
[[ -f $work/package/$file && $(find "$work/package" -type f | wc -l) -eq 1 ]] || die "helm package wrote something other than $file"
cp "$work/package/$file" "$out/$file"
sha256sum "$out/$file" 2> /dev/null | cut -d' ' -f1 || shasum -a 256 "$out/$file" | cut -d' ' -f1
