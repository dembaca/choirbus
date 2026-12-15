"""The release's chart and images (ADR-033, point 9; #811): scripts/pack-chart.sh, and what
.github/workflows/publish.yml keeps apart.

Run: uv run --no-project --with pyyaml==6.0.4 --with pytest pytest tests/helm
Needs `helm` and `git` on the path; without them the script tests are skipped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "pack-chart.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"
REPOSITORY = "dembaca/ai-agent-bus"
DIGESTS = {name: "sha256:" + str(i) * 64 for i, name in enumerate(("auth", "bridge", "console"), start=1)}

needs_helm = pytest.mark.skipif(not (shutil.which("helm") and shutil.which("git")), reason="needs helm and git")


def version() -> str:
    return json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]


def make_repo(tmp_path: Path, *, edit=None) -> tuple[Path, str]:
    """A repository of its own with the script, the plugin's version and the chart, at one commit."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / ".claude-plugin").mkdir()
    shutil.copy(SCRIPT, repo / "scripts" / "pack-chart.sh")
    shutil.copy(ROOT / ".claude-plugin" / "plugin.json", repo / ".claude-plugin" / "plugin.json")
    shutil.copytree(ROOT / "deploy" / "helm" / "choirbus", repo / "deploy" / "helm" / "choirbus")
    if edit:
        edit(repo / "deploy" / "helm" / "choirbus")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test",
                                                  "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, env=env,
                            capture_output=True, text=True).stdout.strip()
    return repo, commit


def pack(repo: Path, commit: str, out: Path, *digests: str, ver: str | None = None,
         repository: str = REPOSITORY) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "TMPDIR": str(out.parent)}
    return subprocess.run(["bash", str(repo / "scripts" / "pack-chart.sh"), commit, ver or version(), str(out),
                           repository, *digests], capture_output=True, text=True, env=env)


def all_digests() -> list[str]:
    return [f"{name}={value}" for name, value in DIGESTS.items()]


def packed(out: Path, name: str) -> str:
    with tarfile.open(out / f"choirbus-{version()}.tgz") as tar:
        member = tar.extractfile(f"choirbus/{name}")
        assert member is not None
        return member.read().decode()


@needs_helm
def test_the_chart_names_the_images_it_was_given(tmp_path):
    repo, commit = make_repo(tmp_path)
    out = tmp_path / "out"
    r = pack(repo, commit, out, *all_digests())
    assert r.returncode == 0, r.stderr
    import hashlib
    assert r.stdout.strip() == hashlib.sha256((out / f"choirbus-{version()}.tgz").read_bytes()).hexdigest()
    values = yaml.safe_load(packed(out, "values.yaml"))
    for name, digest in DIGESTS.items():
        assert values[name]["image"]["digest"] == digest
    assert "@@digest-of-" not in packed(out, "values.yaml")


@needs_helm
def test_the_chart_names_its_commit_and_its_repository(tmp_path):
    repo, commit = make_repo(tmp_path)
    out = tmp_path / "out"
    assert pack(repo, commit, out, *all_digests()).returncode == 0
    meta = yaml.safe_load(packed(out, "Chart.yaml"))
    assert meta["annotations"] == {"org.opencontainers.image.revision": commit}
    assert meta["sources"] == [f"https://github.com/{REPOSITORY}"]
    assert meta["version"] == meta["appVersion"] == version()


@needs_helm
def test_a_packed_chart_renders_with_the_digests_it_was_given(tmp_path):
    repo, commit = make_repo(tmp_path)
    out = tmp_path / "out"
    assert pack(repo, commit, out, *all_digests()).returncode == 0
    unpacked = tmp_path / "unpacked"
    with tarfile.open(out / f"choirbus-{version()}.tgz") as tar:
        tar.extractall(unpacked, filter="data")
    lint = yaml.safe_load((ROOT / "deploy" / "helm" / "choirbus" / "ci" / "lint-values.yaml").read_text())
    for name in ("auth", "bridge", "console"):
        lint[name].pop("image")
    values = tmp_path / "values.yaml"
    values.write_text(yaml.safe_dump(lint))
    rendered = subprocess.run(["helm", "template", "t", str(unpacked / "choirbus"), "-f", str(values),
                               "--set", "console.enabled=true", "--set", "console.publicUrl=https://c.example.test",
                               "--set", "console.issuer=https://a.example.test/r", "--set", "console.clientId=c",
                               "--set", "console.operatorGroup=o", "--set", "console.natsUrl=tls://n.example.test:4222"],
                              capture_output=True, text=True)
    assert rendered.returncode == 0, rendered.stderr
    images = set(re.findall(r"image: \"?(ghcr\.io/[^\"\s]+)", rendered.stdout))
    assert images == {f"ghcr.io/dembaca/choirbus-{n}@{d}" for n, d in DIGESTS.items()}


@needs_helm
@pytest.mark.parametrize("bad, why", [
    (["auth=sha256:" + "a" * 63, "bridge=" + DIGESTS["bridge"], "console=" + DIGESTS["console"]], "not sha256"),
    (["auth=" + DIGESTS["auth"], "bridge=" + DIGESTS["bridge"], "console=" + DIGESTS["console"].upper()], "not sha256"),
    (["auth=" + DIGESTS["auth"], "bridge=" + DIGESTS["bridge"], "console=sha256:@@digest-of-console@@"], "not sha256"),
    (["auth=" + DIGESTS["auth"], "bridge=" + DIGESTS["bridge"], "worker=" + DIGESTS["console"]], "unknown service"),
    (["auth=" + DIGESTS["auth"], "bridge=" + DIGESTS["bridge"], "auth=" + DIGESTS["console"]], "given twice"),
    (["auth=" + DIGESTS["auth"], "bridge=" + DIGESTS["bridge"], "bridge=" + DIGESTS["bridge"]], "given twice"),
])
def test_a_digest_that_is_none_is_refused(tmp_path, bad, why):
    repo, commit = make_repo(tmp_path)
    r = pack(repo, commit, tmp_path / "out", *bad)
    assert r.returncode == 2 and why in r.stderr, r.stderr
    assert not (tmp_path / "out" / f"choirbus-{version()}.tgz").exists()


@needs_helm
def test_a_missing_service_is_refused(tmp_path):
    repo, commit = make_repo(tmp_path)
    r = pack(repo, commit, tmp_path / "out", f"auth={DIGESTS['auth']}")
    assert r.returncode == 2 and "usage" in r.stderr


@needs_helm
def test_a_version_other_than_the_commits_is_refused(tmp_path):
    repo, commit = make_repo(tmp_path)
    r = pack(repo, commit, tmp_path / "out", *all_digests(), ver="0.0.1")
    assert r.returncode == 2 and "plugin.json says" in r.stderr, r.stderr


@needs_helm
def test_a_chart_of_another_version_than_the_tags_is_refused(tmp_path):
    def edit(chart: Path) -> None:
        meta = (chart / "Chart.yaml").read_text()
        (chart / "Chart.yaml").write_text(meta.replace(f"appVersion: {version()}", "appVersion: 0.0.1"))
    repo, commit = make_repo(tmp_path, edit=edit)
    r = pack(repo, commit, tmp_path / "out", *all_digests())
    assert r.returncode == 2 and "appVersion" in r.stderr, r.stderr


@needs_helm
@pytest.mark.parametrize("what", ["twice", "gone"])
def test_a_marker_that_is_not_there_once_is_refused(tmp_path, what):
    def edit(chart: Path) -> None:
        text = (chart / "values.yaml").read_text()
        marker = "sha256:@@digest-of-bridge@@"
        text = text.replace(marker, "sha256:" + "0" * 64) if what == "gone" else text + f"\nextra: {marker}\n"
        (chart / "values.yaml").write_text(text)
    repo, commit = make_repo(tmp_path, edit=edit)
    r = pack(repo, commit, tmp_path / "out", *all_digests())
    assert r.returncode == 2 and "the marker of bridge" in r.stderr, r.stderr


@needs_helm
def test_a_marker_left_in_another_file_fails_the_pack(tmp_path):
    def edit(chart: Path) -> None:
        (chart / "templates" / "NOTES.txt").write_text("sha256:@@digest-of-auth@@\n")
    repo, commit = make_repo(tmp_path, edit=edit)
    r = pack(repo, commit, tmp_path / "out", *all_digests())
    assert r.returncode == 2 and "a digest marker is left in" in r.stderr and "NOTES.txt" in r.stderr, r.stderr


@needs_helm
def test_a_chart_with_its_own_annotations_is_refused(tmp_path):
    def edit(chart: Path) -> None:
        with (chart / "Chart.yaml").open("a") as f:
            f.write("annotations:\n  x: y\n")
    repo, commit = make_repo(tmp_path, edit=edit)
    r = pack(repo, commit, tmp_path / "out", *all_digests())
    assert r.returncode == 2 and "annotations" in r.stderr, r.stderr


@needs_helm
def test_images_the_repository_does_not_own_are_refused(tmp_path):
    repo, commit = make_repo(tmp_path)
    r = pack(repo, commit, tmp_path / "out", *all_digests(), repository="someone-else/ai-agent-bus")
    assert r.returncode == 2 and "ghcr.io/someone-else/choirbus-auth" in r.stderr, r.stderr


@needs_helm
def test_a_commit_that_is_not_there_is_refused(tmp_path):
    repo, _ = make_repo(tmp_path)
    r = pack(repo, "0" * 40, tmp_path / "out", *all_digests())
    assert r.returncode == 2 and "no commit" in r.stderr, r.stderr


# --- the workflow: who may write, and in which order ---------------------------------------

def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def steps_of(job: str) -> list[dict]:
    return workflow()["jobs"][job]["steps"]


def test_only_the_publish_job_writes_and_only_it_has_the_environment():
    jobs = workflow()["jobs"]
    assert workflow()["permissions"] == {}
    for name, job in jobs.items():
        perms = job["permissions"]
        if name == "publish":
            assert perms == {"packages": "write", "attestations": "write", "id-token": "write"}
            assert job["environment"] == "npm-publish"
        else:
            assert perms == {"contents": "read"}, name
            assert "environment" not in job, name


def test_the_publish_job_has_no_checkout_and_runs_nothing_from_the_repository():
    for step in steps_of("publish"):
        assert not step.get("uses", "").startswith("actions/checkout"), step
        assert "scripts/" not in step.get("run", ""), step


def test_the_build_jobs_check_out_the_commit_the_verify_job_named():
    for job in ("build", "pack"):
        (checkout,) = [s for s in steps_of(job) if s.get("uses", "").startswith("actions/checkout")]
        assert checkout["with"]["ref"] == "${{ needs.verify.outputs.commit }}"
        assert checkout["with"]["persist-credentials"] is False


def test_the_publish_job_pushes_the_images_then_the_chart_then_the_npm_packages():
    names = [s.get("name", "") for s in steps_of("publish")]
    at = {key: next(i for i, n in enumerate(names) if n.startswith(key))
          for key in ("push the images", "push the chart", "npm publish")}
    assert at["push the images"] < at["push the chart"] < at["npm publish"]
    attest = [i for i, s in enumerate(steps_of("publish")) if s.get("uses", "").startswith("actions/attest-build-provenance")]
    assert len(attest) == 4
    assert all(i < at["npm publish"] for i in attest)


def test_the_publish_job_checks_what_it_downloaded_and_the_tool_it_runs():
    text = WORKFLOW.read_text()
    assert "sha256sum --strict -c -" in text
    publish = workflow()["jobs"]["publish"]
    assert re.fullmatch(r"v\d+\.\d+\.\d+", publish["env"]["CRANE_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", publish["env"]["CRANE_SHA256"]), "crane's checksum is not pinned"
    for job in workflow()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_a_published_version_is_never_replaced():
    text = WORKFLOW.read_text()
    assert text.count("is already published") >= 3
    assert "crane push" in text and "helm push" in text
    assert "crane push --force" not in text and "helm push --force" not in text and "--overwrite" not in text.replace("overwrite: true", "")


def test_the_tools_of_the_release_path_are_fixed_by_version_and_checksum():
    checks = yaml.safe_load((ROOT / ".github" / "workflows" / "checks.yml").read_text())["jobs"]["release-dry-run"]
    for where, steps in (("build", steps_of("build")), ("publish", steps_of("publish")), ("dry run", checks["steps"])):
        (helm,) = [s for s in steps if s.get("name", "").startswith("helm ")]
        assert re.fullmatch(r"v\d+\.\d+\.\d+", helm["env"]["HELM_VERSION"]), where
        assert re.fullmatch(r"[0-9a-f]{64}", helm["env"]["HELM_SHA256"]), where
        assert "sha256sum --strict -c -" in helm["run"], where
    for where, steps in (("build", steps_of("build")), ("dry run", checks["steps"])):
        (buildx,) = [s for s in steps if s.get("uses", "").startswith("docker/setup-buildx-action")]
        assert re.fullmatch(r"v\d+\.\d+\.\d+", buildx["with"]["version"]), where
        assert re.fullmatch(r"image=moby/buildkit:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", buildx["with"]["driver-opts"]), where


def test_only_a_missing_manifest_counts_as_not_published():
    text = WORKFLOW.read_text()
    assert text.count("MANIFEST_UNKNOWN|NAME_UNKNOWN|status code 404") == 2
    assert "|404'" not in text and "NOT_FOUND" not in text


def test_a_failed_registry_lookup_stops_the_job_and_the_pack_job_restores_no_cache():
    text = WORKFLOW.read_text()
    assert text.count('"$(remote_digest "$ref:$VERSION")" || exit 1') == 2
    (uv,) = [s for s in steps_of("pack") if s.get("uses", "").startswith("astral-sh/setup-uv")]
    assert uv["with"]["enable-cache"] is False
