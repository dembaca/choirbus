"""The Helm chart in deploy/helm/choirbus (ADR-033): what `helm template` renders.

Run: uv run --no-project --with pyyaml==6.0.4 --with pytest pytest tests/helm
Needs `helm` on the path; without it every test is skipped.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy" / "helm" / "choirbus"
LINT_VALUES = CHART / "ci" / "lint-values.yaml"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def render(*extra: str, values: Path | None = LINT_VALUES) -> list[dict]:
    cmd = ["helm", "template", "t", str(CHART)]
    if values is not None:
        cmd += ["-f", str(values)]
    cmd += list(extra)
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def fails(*extra: str, values: Path | None = LINT_VALUES) -> str:
    cmd = ["helm", "template", "t", str(CHART)]
    if values is not None:
        cmd += ["-f", str(values)]
    r = subprocess.run(cmd + list(extra), capture_output=True, text=True)
    assert r.returncode != 0
    return r.stderr


def of_kind(docs: list[dict], kind: str) -> dict:
    (one,) = [d for d in docs if d["kind"] == kind]
    return one


def auth_env(docs: list[dict]) -> dict[str, str]:
    c = of_kind(docs, "Deployment")["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e["value"] for e in c["env"]}


def test_login_service_is_one_replica_recreate():
    d = of_kind(render(), "Deployment")
    assert d["spec"]["replicas"] == 1
    assert d["spec"]["strategy"] == {"type": "Recreate"}


def test_replicas_is_not_a_value():
    docs = render("--set", "auth.replicas=3")
    assert of_kind(docs, "Deployment")["spec"]["replicas"] == 1


def test_seeds_copied_by_init_container_not_root():
    spec = of_kind(render(), "Deployment")["spec"]["template"]["spec"]
    sc = spec["securityContext"]
    assert sc["runAsNonRoot"] and sc["runAsUser"] == 65532 and sc["fsGroup"] == 65532
    vols = {v["name"]: v for v in spec["volumes"]}
    assert vols["seeds-in"]["projected"]["defaultMode"] == 0o440
    assert vols["seeds"]["emptyDir"]["medium"] == "Memory"
    script = spec["initContainers"][0]["args"][0]
    assert "chown" not in script
    assert script.count("chmod 0400") == 4
    assert spec["automountServiceAccountToken"] is False


def test_seed_files_are_the_settings_paths():
    env = auth_env(render())
    for name in ("CB_AUTH_NATS_SEED_FILE", "CB_AUTH_ISSUER_SEED_FILE",
                 "CB_AUTH_XKEY_SEED_FILE", "CB_AUTH_JS_SEED_FILE"):
        assert env[name].startswith("/run/choirbus/")


def test_rendered_names_are_listed_in_env_names():
    listed = (ROOT / "docs" / "env-names.md").read_text()
    for name in auth_env(render()):
        assert f"`{name}`" in listed, name


def test_no_seed_or_token_value_in_the_output():
    docs = render()
    text = yaml.safe_dump(docs)
    assert not re.search(r"\bS[UAXN][A-Z2-7]{50,}\b", text)  # an nkey seed
    assert "kind: Secret\n" not in text


def test_required_values_name_what_is_missing():
    err = fails(values=None, *("--set", "secretMounts.initImage=x"))
    assert "auth.natsUrl" in err


def test_extra_env_cannot_set_a_name_the_chart_owns():
    err = fails("--set", "auth.extraEnv.CB_AUTH_ACCOUNT=OTHER")
    assert "CB_AUTH_ACCOUNT" in err


def test_extra_env_sets_another_name():
    env = auth_env(render("--set", "auth.extraEnv.CB_AUTH_CALLOUT_BURST=50"))
    assert env["CB_AUTH_CALLOUT_BURST"] == "50"


def test_the_digest_marker_is_in_the_repository_values():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert "@@" in values["auth"]["image"]["digest"]


def test_admin_api_needs_its_certificate():
    docs = render("--set", "auth.admin.enabled=true",
                  "--set", "auth.directoryAdminGroup=admins",
                  "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=tls.crt",
                  "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=tls.key")
    env = auth_env(docs)
    assert env["CB_AUTH_ADMIN_LISTEN_ADDR"] == ":8443"
    assert env["CB_AUTH_ADMIN_TLS_CERT_FILE"].endswith("admin-tls.crt")
