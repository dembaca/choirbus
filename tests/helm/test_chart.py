"""The Helm chart in deploy/helm/choirbus (ADR-033): what `helm template` renders.

Run: uv run --no-project --with pyyaml==6.0.4 --with pytest pytest tests/helm
Needs `helm` on the path; without it every test is skipped.
"""

from __future__ import annotations

import copy
import json
import os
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


def _kube(extra: tuple[str, ...]) -> list[str]:
    """A cluster render needs Kubernetes 1.34 (minReadySeconds with Parallel): helm template's own
    default KubeVersion depends on the Helm release, so the tests say it unless a test sets it."""
    return [] if "--kube-version" in extra else ["--kube-version", "1.34.0"]


def render(*extra: str, values: Path | None = LINT_VALUES) -> list[dict]:
    cmd = ["helm", "template", "t", str(CHART)]
    if values is not None:
        cmd += ["-f", str(values)]
    cmd += list(extra) + _kube(extra)
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def fails(*extra: str, values: Path | None = LINT_VALUES) -> str:
    cmd = ["helm", "template", "t", str(CHART)]
    if values is not None:
        cmd += ["-f", str(values)]
    r = subprocess.run(cmd + list(extra) + _kube(extra), capture_output=True, text=True)
    assert r.returncode != 0
    return r.stderr


def of_kind(docs: list[dict], kind: str, component: str = "auth") -> dict:
    """The one object of a kind that belongs to a component (its label)."""
    (one,) = [d for d in docs if d["kind"] == kind
              and d["metadata"]["labels"]["app.kubernetes.io/name"] == f"choirbus-{component}"
              and not d["metadata"]["name"].endswith(("-external", "-release-signers", "-headless"))]
    return one


def env_of(docs: list[dict], component: str) -> dict[str, str]:
    c = of_kind(docs, "Deployment", component)["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e["value"] for e in c["env"]}


def auth_env(docs: list[dict]) -> dict[str, str]:
    return env_of(docs, "auth")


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
    assert not re.search(r"\bS[UAXN][A-Z2-7]{50,}\b", text)  # an nkey seed (the lint values hold none)
    assert "kind: Secret\n" not in text


def test_required_values_name_what_is_missing():
    err = fails("--set", "secretMounts.initImage=x", "--set", "nats.bundled=false", values=None)
    assert "natsUrl" in err


def test_extra_env_cannot_set_a_name_the_chart_owns():
    err = fails("--set", "auth.extraEnv.CB_AUTH_ACCOUNT=OTHER")
    assert "CB_AUTH_ACCOUNT" in err


def test_extra_env_sets_another_name():
    env = auth_env(render("--set", "auth.extraEnv.CB_AUTH_CALLOUT_BURST=50"))
    assert env["CB_AUTH_CALLOUT_BURST"] == "50"


def test_extra_env_cannot_set_a_chart_name_even_when_not_rendered():
    # CB_AUTH_LOBBY is the chart's, though it renders only with auth.lobby set
    err = fails("--set", "auth.extraEnv.CB_AUTH_LOBBY=agents")
    assert "CB_AUTH_LOBBY" in err


def test_the_bridge_key_is_required():
    err = fails("--set", "auth.bridgeNkey=")
    assert "auth.bridgeNkey" in err


def test_the_admin_api_needs_the_administrators_group():
    err = fails("--set", "auth.admin.enabled=true",
                "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24",
                "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=a",
                "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=b")
    assert "auth.directoryAdminGroup" in err


def test_a_digest_marker_stops_the_render():
    err = fails("--set", "auth.image.digest=sha256:@@digest-of-auth@@")
    assert "marker" in err


def test_image_pull_secrets_reach_the_pods():
    docs = render("--set", "imagePullSecrets[0].name=ghcr")
    spec = of_kind(docs, "Deployment")["spec"]["template"]["spec"]
    assert spec["imagePullSecrets"] == [{"name": "ghcr"}]


def test_every_container_is_locked_down():
    for doc in render():
        if doc["kind"] not in ("Deployment", "StatefulSet"):
            continue
        spec = doc["spec"]["template"]["spec"]
        assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
        for c in spec.get("initContainers", []) + spec["containers"]:
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False, c["name"]
            assert sc["readOnlyRootFilesystem"] is True, c["name"]
            assert sc["capabilities"] == {"drop": ["ALL"]}, c["name"]


def test_helm_lint_passes_with_the_lint_values():
    r = subprocess.run(["helm", "lint", str(CHART), "-f", str(LINT_VALUES)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_the_digest_marker_is_in_the_repository_values():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert "@@" in values["auth"]["image"]["digest"]


def test_admin_api_needs_its_certificate():
    docs = render("--set", "auth.admin.enabled=true",
                  "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24",
                  "--set", "auth.directoryAdminGroup=admins",
                  "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=tls.crt",
                  "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=tls.key")
    env = auth_env(docs)
    assert env["CB_AUTH_ADMIN_LISTEN_ADDR"] == ":8443"
    assert env["CB_AUTH_ADMIN_TLS_CERT_FILE"].endswith("admin-tls.crt")


# --- the bundled NATS (slice 2) ---------------------------------------------------------


def nats_conf(*extra: str) -> str:
    return of_kind(render(*extra), "ConfigMap", "nats")["data"]["nats-server.conf"]


def test_chart_copy_of_the_nats_example_is_the_example():
    copy = (CHART / "files" / "nats-server.example.conf").read_text()
    assert copy == (ROOT / "services" / "auth" / "nats-server.example.conf").read_text()


def test_nats_conf_has_no_placeholder_left():
    conf = nats_conf()
    live = [ln for ln in conf.splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in live if re.search(r"<[A-Z_]+>", ln)]
    assert yaml.safe_load(LINT_VALUES.read_text())["nats"]["keys"]["serviceUser"] in conf
    assert 'max_connections: 2000' in conf and "max_file_store: 8GB" in conf


def test_metrics_user_left_out_when_unset_and_kept_when_set():
    conf = nats_conf()
    live = "\n".join(ln for ln in conf.splitlines() if not ln.lstrip().startswith("#"))
    assert "deliver.metrics.presence" not in live
    assert re.search(r'auth_users: \[ "U\w+", "U\w+" \]', live)
    key = "UE" + "E" * 54
    conf = nats_conf("--set", f"nats.keys.metricsUser={key}")
    assert conf.count(key) == 2 and "deliver.metrics.presence" in conf


def test_nats_is_a_statefulset_with_a_claim_and_no_root():
    docs = render()
    s = of_kind(docs, "StatefulSet", "nats")
    assert s["spec"]["replicas"] == 1
    assert s["spec"]["volumeClaimTemplates"][0]["metadata"]["name"] == "data"
    assert s["spec"]["template"]["spec"]["securityContext"]["runAsNonRoot"] is True
    assert "@sha256:" in s["spec"]["template"]["spec"]["containers"][0]["image"]


def test_no_nats_when_not_bundled():
    docs = render("--set", "nats.bundled=false")
    assert not [d for d in docs
                if d["metadata"]["labels"]["app.kubernetes.io/name"] == "choirbus-nats"]


def test_login_service_restarts_after_a_changed_nats_config():
    def hash_of(*extra):
        d = of_kind(render(*extra), "Deployment", "auth")
        return d["spec"]["template"]["metadata"]["annotations"]["checksum/nats-config"]
    assert hash_of() != hash_of("--set", "nats.limits.maxConnections=10")


def test_reloader_is_the_default_and_replaces_the_restart():
    s = of_kind(render(), "StatefulSet", "nats")["spec"]["template"]
    assert s["spec"]["shareProcessNamespace"] is True
    assert [c["name"] for c in s["spec"]["containers"]] == ["nats", "reloader"]
    assert "annotations" not in s["metadata"]


def test_without_a_reloader_image_the_render_stops():
    err = fails("--set", "nats.reloader.image=")
    assert "nats.reloader.image" in err


def test_a_disabled_reloader_restarts_the_pod_on_a_change():
    def sum_of(*extra):
        docs = render("--set", "nats.reloader.enabled=false", *extra)
        return of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["metadata"]["annotations"]["checksum/config"]
    assert sum_of() != sum_of("--set", "nats.limits.maxConnections=10")


def test_the_config_and_the_certificate_are_in_separate_directories():
    c = of_kind(render(), "StatefulSet", "nats")["spec"]["template"]["spec"]["containers"][0]
    mounts = {m["name"]: m["mountPath"] for m in c["volumeMounts"]}
    assert mounts["config"] == "/etc/nats-config" and mounts["tls"] == "/etc/nats/tls"
    assert c["args"] == ["-c", "/etc/nats-config/nats-server.conf"]


def test_the_statefulset_has_a_headless_service():
    docs = render()
    s = of_kind(docs, "StatefulSet", "nats")
    svc = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == s["spec"]["serviceName"]]
    assert svc and svc[0]["spec"]["clusterIP"] == "None"


def test_the_bundled_nats_is_the_default_nats_url():
    err = fails("--set", "auth.natsUrl=", "--set", "nats.bundled=false")
    assert "natsUrl" in err
    env = auth_env(render("--set", "auth.natsUrl="))
    assert env["CB_AUTH_NATS_URL"] == "tls://t-nats:4222"


def test_the_bundled_nats_has_the_account_bus_only():
    err = fails("--set", "auth.account=OTHER")
    assert "BUS" in err
    assert not [d for d in render("--set", "auth.account=OTHER", "--set", "nats.bundled=false")
                if d["kind"] == "StatefulSet"]


def test_external_service_keeps_the_client_address():
    docs = render("--set", "nats.expose.type=LoadBalancer")
    ext = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"].endswith("-external")]
    assert ext[0]["spec"]["externalTrafficPolicy"] == "Local"


# --- the rendered configuration, checked by a real nats-server -----------------------------

NATS_SERVER = Path.home() / "go" / "bin" / "nats-server"


def _nkey(prefix: int) -> str:
    """A well-formed public nkey (prefix byte, 32 bytes, CRC-16/XMODEM, base32)."""
    import base64
    import os

    raw = bytes([prefix]) + os.urandom(32)
    crc = 0
    for b in raw:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return base64.b32encode(raw + crc.to_bytes(2, "little")).decode().rstrip("=")


def _check_with_nats_server(tmp_path: Path, with_metrics: bool, cluster: bool = False) -> subprocess.CompletedProcess:
    cert, key = tmp_path / "tls.crt", tmp_path / "tls.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=nats.example.test",
         "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    sets = [
        "--set", f"nats.keys.serviceUser={_nkey(20 << 3)}",
        "--set", f"nats.keys.jsUser={_nkey(20 << 3)}",
        "--set", f"nats.keys.issuer={_nkey(0)}",
        "--set", f"nats.keys.xkey={_nkey(23 << 3)}",
    ]
    if with_metrics:
        sets += ["--set", f"nats.keys.metricsUser={_nkey(20 << 3)}"]
    if cluster:
        sets += list(CLUSTER_SETS)
    conf = nats_conf(*sets)
    if cluster:  # the routes' certificate files: the same made-up pair serves as CA, certificate and key
        cdir = tmp_path / "cluster-tls"
        cdir.mkdir()
        (cdir / "ca.crt").write_bytes(cert.read_bytes())
        (cdir / "tls.crt").write_bytes(cert.read_bytes())
        (cdir / "tls.key").write_bytes(key.read_bytes())
        conf = conf.replace("/etc/nats/cluster-tls", str(cdir))
    conf = conf.replace("/etc/nats/tls/tls.crt", str(cert)).replace("/etc/nats/tls/tls.key", str(key))
    conf = conf.replace("/data/jetstream", str(tmp_path / "js")).replace("/var/run/nats", str(tmp_path))
    path = tmp_path / "nats.conf"
    path.write_text(conf)
    env = {**os.environ, "SERVER_NAME": "t-nats-0"}
    return subprocess.run([str(NATS_SERVER), "-t", "-c", str(path)], capture_output=True, text=True, env=env)


@pytest.mark.skipif(not NATS_SERVER.exists() or shutil.which("openssl") is None,
                    reason="nats-server (in ~/go/bin) or openssl is missing")
@pytest.mark.parametrize("with_metrics, cluster", [(False, False), (True, False), (False, True)])
def test_nats_server_accepts_the_rendered_conf(tmp_path, with_metrics, cluster):
    r = _check_with_nats_server(tmp_path, with_metrics, cluster)
    assert r.returncode == 0, r.stderr + r.stdout


# --- more than one NATS node (#1253) -------------------------------------------------------

CLUSTER_VALUES = CHART / "ci" / "cluster-values.yaml"
CLUSTER_SETS = (
    "--set", "nats.replicas=3", "--set", "nats.clusterPreview=true",
    "--set", "nats.cluster.tls.secretName=t-cluster-tls", "--set", "nats.cluster.backupDone=true",
)


def _without(*names: str) -> list[str]:
    """CLUSTER_SETS with the guard values named (the part after `nats.`) turned off."""
    off = {"clusterPreview": "false", "cluster.tls.secretName": "", "cluster.backupDone": "false"}
    sets = list(CLUSTER_SETS)
    for n in names:
        sets += ["--set", f"nats.{n}={off[n]}"]
    return sets


def test_one_node_is_the_default_and_renders_no_cluster():
    docs = render()
    assert of_kind(docs, "StatefulSet", "nats")["spec"]["replicas"] == 1
    assert "cluster {" not in nats_conf() and "server_name" not in nats_conf()
    assert not [d for d in docs if d["kind"] == "PodDisruptionBudget"]
    assert "CB_AUTH_JS_REPLICAS" not in auth_env(docs)
    svc = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"].endswith("-headless")][0]
    assert [p["port"] for p in svc["spec"]["ports"]] == [4222] and "publishNotReadyAddresses" not in svc["spec"]
    np = of_kind(docs, "NetworkPolicy", "nats")
    assert "6222" not in json.dumps(np)


@pytest.mark.parametrize("n", ["2", "4", "0", "-1", "abc"])
def test_only_1_3_or_5_nodes(n):
    assert "nats.replicas: 1, 3 or 5" in fails("--set", f"nats.replicas={n}")


def test_replicas_needs_the_bundled_nats():
    assert "nats.bundled" in fails("--set", "nats.bundled=false", "--set", "nats.replicas=3")


def test_three_nodes_need_the_preview_flag():
    err = fails(*_without("clusterPreview"))
    assert "more than one NATS node is not released yet" in err and "ADR-046" in err and "clusterPreview" in err


def test_three_nodes_need_the_certificate_secret():
    assert "nats.cluster.tls.secretName" in fails(*_without("cluster.tls.secretName"))


def test_three_nodes_need_the_backup_flag():
    err = fails(*_without("cluster.backupDone"))
    assert "this release must be new" in err and "backed up and restored into it" in err and "does not adopt" in err


def test_the_guards_are_never_one_flag():
    # any one of the three left out stops the render, whatever the other two say
    for n in ("clusterPreview", "cluster.tls.secretName", "cluster.backupDone"):
        fails(*_without(n))


def test_three_nodes_render_the_cluster():
    docs = render(*CLUSTER_SETS)
    s = of_kind(docs, "StatefulSet", "nats")
    assert s["spec"]["replicas"] == 3
    conf = nats_conf(*CLUSTER_SETS)
    assert "server_name: $SERVER_NAME" in conf and 'name: "t-nats"' in conf and 'listen: "0.0.0.0:6222"' in conf
    for i in range(3):
        assert f'"nats://t-nats-{i}.t-nats-headless:6222"' in conf
    assert '"nats://t-nats-3.' not in conf
    assert "verify: true" in conf and 'ca_file: "/etc/nats/cluster-tls/ca.crt"' in conf
    pod = s["spec"]["template"]["spec"]
    nats = pod["containers"][0]
    assert {"name": "SERVER_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}} in nats["env"]
    assert {"name": "cluster", "containerPort": 6222} in nats["ports"]
    vols = {v["name"]: v for v in pod["volumes"]}
    assert vols["cluster-tls"]["secret"]["secretName"] == "t-cluster-tls"
    assert "js-enabled-only" in nats["readinessProbe"]["exec"]["command"][-1]
    assert pod["affinity"]["podAntiAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"]
    head = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "t-nats-headless"][0]["spec"]
    assert {"name": "cluster", "port": 6222, "targetPort": "cluster"} in head["ports"]
    assert head["publishNotReadyAddresses"] is True
    # the public Service and the external one never carry 6222
    for d in docs:
        if d["kind"] == "Service" and not d["metadata"]["name"].endswith("-headless"):
            assert 6222 not in [p["port"] for p in d["spec"]["ports"]]


def test_three_nodes_have_a_budget_and_a_network_rule():
    docs = render(*CLUSTER_SETS)
    (pdb,) = [d for d in docs if d["kind"] == "PodDisruptionBudget"]
    assert pdb["spec"]["maxUnavailable"] == 1
    assert pdb["spec"]["selector"]["matchLabels"]["app.kubernetes.io/name"] == "choirbus-nats"
    np = of_kind(docs, "NetworkPolicy", "nats")["spec"]
    sel = {"podSelector": {"matchLabels": {"app.kubernetes.io/instance": "t", "app.kubernetes.io/name": "choirbus-nats"}}}
    assert {"from": [sel], "ports": [{"port": 6222, "protocol": "TCP"}]} in np["ingress"]
    assert {"to": [sel], "ports": [{"port": 6222, "protocol": "TCP"}]} in np["egress"]
    # 6222 is open to nobody else, in no other policy
    for d in docs:
        if d["kind"] == "NetworkPolicy":
            for rule in d["spec"].get("ingress", []) + d["spec"].get("egress", []):
                if any(p["port"] == 6222 for p in rule["ports"]):
                    assert d["metadata"]["labels"]["app.kubernetes.io/name"] == "choirbus-nats"
                    assert list(rule)[0] in ("from", "to") and rule.get("from", rule.get("to")) == [sel]


def test_three_nodes_tell_the_login_service_the_count():
    assert auth_env(render(*CLUSTER_SETS))["CB_AUTH_JS_REPLICAS"] == "3"
    assert auth_env(render(*CLUSTER_SETS, "--set", "nats.replicas=5"))["CB_AUTH_JS_REPLICAS"] == "5"
    assert "CB_AUTH_JS_REPLICAS" in fails(*CLUSTER_SETS, "--set", "auth.extraEnv.CB_AUTH_JS_REPLICAS=1")


def test_with_another_nats_extra_env_may_set_the_count():
    env = auth_env(render("--set", "nats.bundled=false", "--set", "auth.extraEnv.CB_AUTH_JS_REPLICAS=3"))
    assert env["CB_AUTH_JS_REPLICAS"] == "3"


def _sets_without(name: str) -> list[str]:
    """CLUSTER_SETS minus the --set pair of one value (the part after `nats.`)."""
    pairs = list(zip(CLUSTER_SETS[::2], CLUSTER_SETS[1::2], strict=True))
    return [x for pair in pairs if not pair[1].startswith(f"nats.{name}=") for x in pair]


def test_the_guards_read_a_string_false_as_false():
    # --set-string gives "false", which a plain `if` reads as true: only "true" answers a guard
    for n in ("clusterPreview", "cluster.backupDone"):
        fails(*_sets_without(n), "--set-string", f"nats.{n}=false")
    docs = render(*_sets_without("clusterPreview"), "--set-string", "nats.clusterPreview=true")
    assert of_kind(docs, "StatefulSet", "nats")["spec"]["replicas"] == 3


def test_three_nodes_wait_before_the_next_node_is_restarted():
    # the readiness probe is green before a node has caught up: minReadySeconds holds the roll
    assert of_kind(render(*CLUSTER_SETS), "StatefulSet", "nats")["spec"]["minReadySeconds"] == 30
    custom = render(*CLUSTER_SETS, "--set", "nats.cluster.minReadySeconds=90")
    assert of_kind(custom, "StatefulSet", "nats")["spec"]["minReadySeconds"] == 90
    assert "minReadySeconds" not in of_kind(render(), "StatefulSet", "nats")["spec"]
    # an explicit 0 is 0 (the default only fills an unset value)
    zero = render(*CLUSTER_SETS, "--set", "nats.cluster.minReadySeconds=0")
    assert of_kind(zero, "StatefulSet", "nats")["spec"]["minReadySeconds"] == 0


def test_a_cluster_starts_its_pods_together_and_one_node_stays_as_it_was():
    # OrderedReady plus minReadySeconds would start each pod 30 s after the previous one is ready
    # on a fresh install: the cluster would form late. Immutable, so only the cluster sets it.
    assert of_kind(render(*CLUSTER_SETS), "StatefulSet", "nats")["spec"]["podManagementPolicy"] == "Parallel"
    assert "podManagementPolicy" not in of_kind(render(), "StatefulSet", "nats")["spec"]


def _immutable_fields(sts: dict) -> dict:
    """What Kubernetes does not let an upgrade change on an existing StatefulSet (the selector, the
    service name, the pod management policy, the claim templates): no version label, no image."""
    spec = sts["spec"]
    return {k: spec.get(k) for k in ("serviceName", "selector", "podManagementPolicy", "volumeClaimTemplates")}


def test_a_cluster_marks_its_claims_and_one_node_changes_nothing():
    # The chart's lookup refuses a cluster on an old single node's claim `data-<name>-0` that has no
    # cluster label. volumeClaimTemplates and podManagementPolicy are immutable: only a cluster
    # renders them new; a one-node StatefulSet keeps what 0.132.0 rendered in those fields, or every
    # existing release would fail at its next upgrade. The golden file is compared in those fields
    # only, so a version bump (labels, image) does not turn it red.
    claim = of_kind(render(*CLUSTER_SETS), "StatefulSet", "nats")["spec"]["volumeClaimTemplates"][0]
    assert claim["metadata"]["labels"]["choirbus.io/nats-cluster"] == "true"
    one = of_kind(render(), "StatefulSet", "nats")
    assert "labels" not in one["spec"]["volumeClaimTemplates"][0]["metadata"]
    golden = ROOT / "tests" / "helm" / "golden" / "nats-statefulset-one-node.yaml"
    assert _immutable_fields(one) == _immutable_fields(yaml.safe_load(golden.read_text()))  # release name t


def test_the_golden_comparison_turns_red_for_a_policy_or_a_claim_label():
    golden = _immutable_fields(yaml.safe_load(
        (ROOT / "tests" / "helm" / "golden" / "nats-statefulset-one-node.yaml").read_text()))
    one = of_kind(render(), "StatefulSet", "nats")
    assert _immutable_fields(one) == golden
    policy = copy.deepcopy(one)
    policy["spec"]["podManagementPolicy"] = "Parallel"
    assert _immutable_fields(policy) != golden
    labelled = copy.deepcopy(one)
    labelled["spec"]["volumeClaimTemplates"][0]["metadata"]["labels"] = {"choirbus.io/nats-cluster": "true"}
    assert _immutable_fields(labelled) != golden
    bumped = copy.deepcopy(one)
    bumped["metadata"]["labels"]["app.kubernetes.io/version"] = "9.9.9"
    bumped["spec"]["template"]["spec"]["containers"][0]["image"] = "x@sha256:0"
    assert _immutable_fields(bumped) == golden  # a bump alone changes nothing compared


def test_a_cluster_needs_kubernetes_1_34_and_one_node_asks_no_version():
    # Parallel pod management takes minReadySeconds out of the rolling update before 1.34
    err = fails(*CLUSTER_SETS, "--kube-version", "1.33.5")
    assert "needs Kubernetes 1.34 or later for minReadySeconds to hold in a rolling update" in err
    assert "--kube-version" in err
    for ok in ("1.34.0", "v1.35.2-gke.1000"):
        assert of_kind(render(*CLUSTER_SETS, "--kube-version", ok), "StatefulSet", "nats")["spec"]["replicas"] == 3
    # one node: no version check, the same objects at any version
    old = render("--kube-version", "1.28.0")
    assert old == render("--kube-version", "1.34.0")


# `lookup` answers nothing under helm template, so the refusal is a named template that takes what
# lookup would have returned; the test renders it through a copy of the chart with one more file.
GUARD_TEMPLATE = (
    '{{- $r := include "choirbus.natsChangeRefusal" (dict "name" "t-nats" "replicas" (int .Values.gt.replicas)'
    ' "existing" (default dict .Values.gt.existing) "claim" (default dict .Values.gt.claim)) -}}\n'
    'refusal: {{ $r | quote }}\n'
)


def _sts(was: int, labelled: object = None, claims: bool = True) -> dict:
    spec: dict = {"replicas": was}
    if claims:
        meta: dict = {"name": "data"}
        if labelled is not None:
            meta["labels"] = {"choirbus.io/nats-cluster": labelled}
        spec["volumeClaimTemplates"] = [{"metadata": meta}]
    return {"spec": spec}


def _claim(labelled: object = None) -> dict:
    return {"metadata": {"name": "data-t-nats-0", **({"labels": {"choirbus.io/nats-cluster": labelled}} if labelled is not None else {})}}


GUARD_CASES = [
    # (id, requested, existing StatefulSet, claim, refused)
    ("one-on-one", 1, _sts(1), None, False),
    ("one-to-three", 3, _sts(1), None, True),
    ("three-to-one", 1, _sts(3, "true"), None, True),
    ("three-on-three", 3, _sts(3, "true"), None, False),
    ("single-at-0-to-three", 3, _sts(0), None, True),
    ("cluster-at-0-to-three", 3, _sts(0, "true"), None, False),
    ("single-at-0-to-one", 1, _sts(0), None, False),
    ("cluster-at-0-to-one", 1, _sts(0, "true"), None, True),
    ("single-without-claim-templates-to-one", 1, _sts(1, claims=False), None, False),
    ("single-without-claim-templates-at-0-to-one", 1, _sts(0, claims=False), None, False),
    ("single-without-claim-templates-at-0-to-three", 3, _sts(0, claims=False), None, True),
    ("label-false-is-no-cluster-to-three", 3, _sts(0, "false"), None, True),
    ("label-false-is-no-cluster-to-one", 1, _sts(0, "false"), None, False),
    # a cluster scaled down to 1 by hand is still a cluster: the label says what it was
    ("cluster-scaled-to-one-to-three", 3, _sts(1, "true"), None, False),
    ("cluster-scaled-to-one-to-one", 1, _sts(1, "true"), None, True),
    ("cluster-of-two-to-three", 3, _sts(2, "true"), None, False),
    ("two-without-label-to-one", 1, _sts(2), None, True),
    ("old-claim-to-three", 3, None, _claim(), True),
    ("cluster-claim-to-three", 3, None, _claim("true"), False),
    ("nothing-to-one", 1, None, None, False),
    ("nothing-to-three", 3, None, None, False),
]


@pytest.fixture(scope="module")
def guard_chart(tmp_path_factory) -> Path:
    dst = tmp_path_factory.mktemp("guard") / "choirbus"
    shutil.copytree(CHART, dst)
    (dst / "templates" / "zz-guard.yaml").write_text(GUARD_TEMPLATE)
    return dst


@pytest.mark.parametrize("name, replicas, existing, claim, refused", GUARD_CASES, ids=[c[0] for c in GUARD_CASES])
def test_the_replica_change_refusal_for_what_lookup_would_return(guard_chart, tmp_path, name, replicas, existing, claim, refused):
    vals = tmp_path / "gt.json"
    vals.write_text(json.dumps({"gt": {"replicas": replicas, "existing": existing, "claim": claim}}))
    cmd = ["helm", "template", "t", str(guard_chart), "-f", str(LINT_VALUES), "-f", str(vals),
           "--show-only", "templates/zz-guard.yaml"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    said = yaml.safe_load(r.stdout)["refusal"]
    assert bool(said) == refused, said
    if refused:
        assert "operator guide" in said and "nats" in said


def test_the_chart_fails_with_the_refusal_text():
    # nats.yaml turns the template's answer into the render's failure; helm template has no cluster
    # to ask, so what stays untested offline is only the two `lookup` calls themselves
    src = (CHART / "templates" / "nats.yaml").read_text()
    assert 'include "choirbus.natsChangeRefusal"' in src and src.count('lookup "') == 2


def test_a_one_node_install_looks_up_no_claim():
    # no new RBAC right for a one-node install: the claim is read only when a cluster is asked for
    src = (CHART / "templates" / "nats.yaml").read_text()
    i = src.index('lookup "v1" "PersistentVolumeClaim"')
    guard = src[:i].rsplit("{{- if ", 1)[1].split(" -}}", 1)[0]
    assert guard == "and $cluster (not $existing)", guard


def test_the_routes_are_not_advertised_to_clients():
    assert "no_advertise: true" in nats_conf(*CLUSTER_SETS)
    assert "no_advertise" not in nats_conf()


def test_the_replica_change_guard_stays_quiet_without_a_cluster_to_ask():
    # `helm template` has no cluster: lookup answers nothing, so no change is refused (the guard
    # itself cannot be tested offline: helm cannot fake lookup)
    render()
    render(*CLUSTER_SETS)


def test_the_login_service_can_be_paused_for_a_restore():
    # a new release's login service would make empty streams before the restore: auth.paused renders 0
    assert of_kind(render(), "Deployment")["spec"]["replicas"] == 1
    assert of_kind(render("--set", "auth.paused=true"), "Deployment")["spec"]["replicas"] == 0
    assert of_kind(render("--set-string", "auth.paused=false"), "Deployment")["spec"]["replicas"] == 1


def test_the_cluster_values_file_lints_and_renders():
    docs = render("-f", str(CLUSTER_VALUES))
    assert of_kind(docs, "StatefulSet", "nats")["spec"]["replicas"] == 3
    r = subprocess.run(["helm", "lint", str(CHART), "-f", str(LINT_VALUES), "-f", str(CLUSTER_VALUES),
                        "--kube-version", "1.34.0"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


# --- the bridge (slice 3) ---------------------------------------------------------------


def test_bridge_is_one_replica_recreate_and_not_root():
    d = of_kind(render(), "Deployment", "bridge")
    assert d["spec"]["replicas"] == 1 and d["spec"]["strategy"] == {"type": "Recreate"}
    sc = d["spec"]["template"]["spec"]["securityContext"]
    assert sc["runAsNonRoot"] and sc["fsGroup"] == 65532
    script = d["spec"]["template"]["spec"]["initContainers"][0]["args"][0]
    assert "chown" not in script and script.count("chmod 0400") == 2


def test_bridge_names_are_listed_in_env_names():
    listed = (ROOT / "docs" / "env-names.md").read_text()
    env = env_of(render("--set", "bridge.secrets.signingKey.name=k",
                        "--set", "bridge.secrets.signingKey.key=signing",
                        "--set", "bridge.release.signers=ssh-ed25519 AAAA",
                        "--set", "bridge.release.version=latest",
                        "--set", "bridge.consoleUrl=https://console.example.test",
                        "--set", "bridge.trustedProxies=10.0.0.0/8"), "bridge")
    for name in env:
        assert f"`{name}`" in listed, name
    assert env["CB_BRIDGE_SIGNING_KEY_FILE"] == "/run/choirbus/signing.key"
    assert env["CB_BRIDGE_RELEASE_SIGNERS_FILE"] == "/etc/choirbus/release-signers"


def test_bridge_removed_names_are_never_rendered():
    env = env_of(render(), "bridge")
    assert not [n for n in env if "COMMAND" in n or n == "CB_BRIDGE_RECORDS_BUCKET"]


def test_bridge_requires_mattermost_and_names_what_is_missing():
    err = fails("--set", "bridge.mattermost.url=")
    assert "bridge.mattermost.url" in err


def test_bridge_extra_env_cannot_override_a_chart_name():
    err = fails("--set", "bridge.extraEnv.CB_BRIDGE_MM_URL=x")
    assert "CB_BRIDGE_MM_URL" in err


def test_bridge_renders_the_chat_links_site_only_when_set():
    """#796: bridge.mattermost.site is CB_BRIDGE_MM_SITE, the console's chat links' own
    address; empty leaves it unset, and the chart's own names cannot be overridden."""
    env = env_of(render("--set", "bridge.mattermost.site=https://chat.example.test"), "bridge")
    assert env.get("CB_BRIDGE_MM_SITE") == "https://chat.example.test"
    assert "CB_BRIDGE_MM_SITE" not in env_of(render(), "bridge")
    err = fails("--set", "bridge.extraEnv.CB_BRIDGE_MM_SITE=x")
    assert "CB_BRIDGE_MM_SITE" in err


def test_bridge_has_no_nats_static_user_in_the_conf():
    assert "bridge" not in " ".join(
        ln for ln in nats_conf().splitlines() if "nkey:" in ln
    )


# --- the console (slice 4) ---------------------------------------------------------------

CONSOLE = [
    "--set", "console.enabled=true",
    "--set", "console.publicUrl=https://c.example.test",
    "--set", "console.issuer=https://a.example.test/realms/x",
    "--set", "console.clientId=console",
    "--set", "console.operatorGroup=ops",
    "--set", "console.natsUrl=tls://nats.example.test:4222",
]


METRICS = ["--set", "console.metrics.seed.name=m", "--set", "console.metrics.seed.key=seed",
           "--set", "console.metrics.token.name=m", "--set", "console.metrics.token.key=token",
           "--set", "nats.keys.metricsUser=U" + "M" * 55]
PROXIES = ["--set", "console.trustedProxies=10.0.0.0/8", "--set", "bridge.trustedProxies=10.0.0.0/8"]


def test_console_is_off_by_default():
    assert not [d for d in render() if d["metadata"]["labels"]["app.kubernetes.io/name"] == "choirbus-console"]


def test_console_names_are_listed_in_env_names():
    listed = (ROOT / "docs" / "env-names.md").read_text()
    env = env_of(render(*CONSOLE,
                        "--set", "console.directoryApi=https://auth.example.test:8443",
                        "--set", "console.trustedProxies=10.0.0.0/8",
                        "--set", "console.serve.natsUrl=tls://nats.example.test:4222",
                        "--set", "console.serve.recordsUrl=https://c.example.test",
                        "--set", "console.serve.agentLobby=agents",
                        "--set", "console.pin.tag=v0.120.0",
                        "--set", "console.pin.commit=" + "a" * 40,
                        "--set", "console.pin.tagObject=object x",
                        "--set", "console.pin.releaseSigners=ssh-ed25519 AAAA"), "console")
    for name in env:
        assert f"`{name}`" in listed, name
    assert env["CB_CONSOLE_RELEASE_SIGNERS_FILE"] == "/etc/choirbus/release-signers"
    assert env["CB_CONSOLE_PIN_TAG_FILE"] == "/etc/choirbus/pin-tag"


def test_console_serves_an_external_nats_address_only_when_set():
    """#1280: console.serve.natsExternalUrl is CB_CONSOLE_SERVE_NATS_EXTERNAL_URL; unset, no variable."""
    name = "CB_CONSOLE_SERVE_NATS_EXTERNAL_URL"
    assert name not in env_of(render(*CONSOLE), "console")
    env = env_of(render(*CONSOLE, "--set", "console.serve.natsExternalUrl=wss://bus.example.test"), "console")
    assert env[name] == "wss://bus.example.test"
    err = fails(*CONSOLE, "--set", "console.extraEnv." + name + "=x")
    assert name in err


def test_console_names_what_is_missing():
    err = fails("--set", "console.enabled=true")
    assert "console.publicUrl" in err


def test_metrics_page_copies_both_files_into_the_private_directory():
    docs = render(*CONSOLE, *METRICS)
    env = env_of(docs, "console")
    assert env["CB_CONSOLE_METRICS_NKEY_SEED_FILE"] == "/run/choirbus/metrics.seed"
    assert env["CB_CONSOLE_METRICS_TOKEN_FILE"] == "/run/choirbus/metrics.token"
    script = of_kind(docs, "Deployment", "console")["spec"]["template"]["spec"]["initContainers"][0]["args"][0]
    assert script.count("chmod 0400") == 2


def test_ingress_sends_register_paths_to_the_bridge():
    docs = render(*CONSOLE, *PROXIES, "--set", "console.ingress.enabled=true",
                  "--set", "console.ingress.host=c.example.test")
    ing = of_kind(docs, "Ingress", "console")
    paths = {p["path"]: p["backend"]["service"] for p in ing["spec"]["rules"][0]["http"]["paths"]}
    assert paths["/register/v1/"]["name"].endswith("-bridge") and paths["/register/v1/"]["port"]["number"] == 8095
    assert paths["/"]["name"].endswith("-console")

ROUTE = ["--set", "console.route.enabled=true", "--set", "console.route.parentRefs[0].name=apps",
         "--set", "console.route.parentRefs[0].namespace=gw", "--set", "console.route.parentRefs[0].sectionName=https-0",
         "--set", "console.route.hostnames[0]=c.example.test"]


def _paths_of_route(route: dict) -> dict[str, tuple[str, int]]:
    """The HTTPRoute's path prefixes and the backend each sends to."""
    out = {}
    for rule in route["spec"]["rules"]:
        (match,) = rule["matches"]
        (backend,) = rule["backendRefs"]
        assert match["path"]["type"] == "PathPrefix"
        out[match["path"]["value"]] = (backend["name"], backend["port"])
    return out


def test_the_console_route_is_off_by_default_and_takes_the_ingress_paths_only():
    """#1075: no HTTPRoute for the console unless console.route.enabled; on, it carries exactly the
    Ingress's two paths with the same backends (/register/v1/ to the bridge, the rest to the
    console), on the gateway and host names given, and nothing more."""
    assert not [d for d in render(*CONSOLE, *PROXIES) if d["kind"] == "HTTPRoute"]
    docs = render(*CONSOLE, *PROXIES, *ROUTE, "--set", "console.ingress.enabled=true",
                  "--set", "console.ingress.host=c.example.test")
    route = of_kind(docs, "HTTPRoute", "console")
    assert route["spec"]["parentRefs"] == [{"name": "apps", "namespace": "gw", "sectionName": "https-0"}]
    assert route["spec"]["hostnames"] == ["c.example.test"]
    ing = of_kind(docs, "Ingress", "console")
    ingress = {p["path"]: (p["backend"]["service"]["name"], p["backend"]["service"]["port"]["number"])
               for p in ing["spec"]["rules"][0]["http"]["paths"]}
    fleet = {"/v1/fleet": ("t-console", 8747)}  # #1287: the stream's own rule, below
    assert _paths_of_route(route) == ingress | fleet == {"/register/v1/": ("t-bridge", 8095), "/": ("t-console", 8747)} | fleet


def test_the_fleet_stream_has_its_own_rule_without_a_request_timeout():
    """#1287: a gateway that ends a response after its request timeout cuts /v1/fleet; the route's
    rule for it carries console.route.streamTimeout (default 0s), left out when empty."""
    def rule(*extra: str) -> dict:
        route = of_kind(render(*CONSOLE, *PROXIES, *ROUTE, *extra), "HTTPRoute", "console")
        (found,) = [r for r in route["spec"]["rules"] if r["matches"][0]["path"]["value"] == "/v1/fleet"]
        return found
    assert rule()["timeouts"] == {"request": "0s"}
    assert rule("--set", "console.route.streamTimeout=1h")["timeouts"] == {"request": "1h"}
    assert "timeouts" not in rule("--set", "console.route.streamTimeout=")


def test_the_console_route_needs_its_gateway_its_host_and_the_proxies():
    assert "trustedProxies" in fails(*CONSOLE, *ROUTE)
    assert "parentRefs" in fails(*CONSOLE, *PROXIES, "--set", "console.route.enabled=true",
                                 "--set", "console.route.hostnames[0]=c.example.test")
    assert "hostnames" in fails(*CONSOLE, *PROXIES, "--set", "console.route.enabled=true",
                                "--set", "console.route.parentRefs[0].name=apps")


def test_bridge_has_no_liveness_probe_a_stuck_home_must_not_restart_it():
    c = of_kind(render(), "Deployment", "bridge")["spec"]["template"]["spec"]["containers"][0]
    assert "livenessProbe" not in c and c["readinessProbe"]["httpGet"]["path"] == "/healthz"


def test_bridge_extra_env_cannot_set_an_unrendered_chart_name():
    err = fails("--set", "bridge.extraEnv.CB_BRIDGE_CONSOLE_URL=https://x.example.test")
    assert "CB_BRIDGE_CONSOLE_URL" in err


def test_bridge_digest_marker_and_pull_secrets():
    assert "marker" in fails("--set", "bridge.image.digest=sha256:@@digest-of-bridge@@")
    spec = of_kind(render("--set", "imagePullSecrets[0].name=ghcr"), "Deployment", "bridge")["spec"]["template"]["spec"]
    assert spec["imagePullSecrets"] == [{"name": "ghcr"}]


def test_bridge_uses_the_bundled_nats_by_default():
    assert env_of(render("--set", "bridge.natsUrl="), "bridge")["CB_BRIDGE_NATS_URL"] == "tls://t-nats:4222"


def test_console_liveness_is_livez_and_readiness_healthz():
    c = of_kind(render(*CONSOLE), "Deployment", "console")["spec"]["template"]["spec"]["containers"][0]
    assert c["livenessProbe"]["httpGet"]["path"] == "/livez"
    assert c["readinessProbe"]["httpGet"]["path"] == "/healthz"


def test_a_partial_pin_stops_the_render():
    err = fails(*CONSOLE, "--set", "console.pin.tag=v0.120.0")
    assert "tagObject" in err


def test_metrics_turns_the_login_service_on_and_opens_the_port():
    docs = render(*CONSOLE, *METRICS)
    assert auth_env(docs)["CB_AUTH_CONSOLE_METRICS"] == "true"
    spec = of_kind(docs, "Deployment", "console")["spec"]["template"]["spec"]["containers"][0]
    assert {"name": "metrics", "containerPort": 8748} in spec["ports"]
    svc = of_kind(docs, "Service", "console")["spec"]["ports"]
    assert {"name": "metrics", "port": 8748, "targetPort": "metrics"} in svc
    assert "CB_AUTH_CONSOLE_METRICS" not in auth_env(render(*CONSOLE))


def test_metrics_without_the_metrics_user_stops_the_render():
    err = fails(*CONSOLE, "--set", "console.metrics.seed.name=m", "--set", "console.metrics.seed.key=s",
                "--set", "console.metrics.token.name=m", "--set", "console.metrics.token.key=t")
    assert "metricsUser" in err


def test_an_ingress_needs_the_proxies():
    err = fails(*CONSOLE, "--set", "console.ingress.enabled=true", "--set", "console.ingress.host=c.example.test")
    assert "trustedProxies" in err


def test_the_bridge_links_the_console_by_default():
    env = env_of(render(*CONSOLE), "bridge")
    assert env["CB_BRIDGE_CONSOLE_URL"] == "https://c.example.test"


def test_console_extra_env_digest_marker_and_default_nats():
    assert "CB_CONSOLE_PIN_TAG_FILE" in fails(*CONSOLE, "--set", "console.extraEnv.CB_CONSOLE_PIN_TAG_FILE=x")
    assert "marker" in fails(*CONSOLE, "--set", "console.image.digest=sha256:@@digest-of-console@@")
    env = env_of(render(*CONSOLE, "--set", "console.natsUrl="), "console")
    assert env["CB_CONSOLE_NATS_URL"] == "tls://t-nats:4222"


# --- NetworkPolicies (default on) ----------------------------------------------------------

ADMIN = ["--set", "auth.directoryAdminGroup=admins", "--set", "auth.admin.enabled=true",
         "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=a",
         "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=b",
         "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24"]
CONSOLE_FULL = CONSOLE + ["--set", "auth.consoleClientId=console", "--set", "auth.operatorGroup=ops"]


def policies(*extra: str) -> dict[str, dict]:
    """The NetworkPolicies by component (the label of the pods they select)."""
    out = {}
    for d in render(*extra):
        if d["kind"] == "NetworkPolicy":
            out[d["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"].removeprefix("choirbus-")] = d
    return out


def to_ports(rules: list[dict]) -> list[tuple[str, list[int]]]:
    return [(("peers" if r.get("to") or r.get("from") else "any"), [p["port"] for p in r["ports"]])
            for r in rules]


def test_every_pod_of_the_chart_is_denied_by_default():
    ps = policies()
    assert sorted(ps) == ["auth", "bridge", "nats"]
    for p in ps.values():
        assert p["spec"]["policyTypes"] == ["Ingress", "Egress"]
        assert p["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/instance"] == "t"


def test_policies_follow_the_components_that_run():
    assert sorted(policies(*CONSOLE_FULL)) == ["auth", "bridge", "console", "nats"]
    assert sorted(policies("--set", "nats.bundled=false")) == ["auth", "bridge"]


def test_policies_can_be_turned_off():
    assert policies("--set", "networkPolicy.enabled=false") == {}


def test_nats_takes_4222_from_anywhere_and_from_the_charts_pods():
    ps = policies()["nats"]["spec"]
    assert [(r.get("from"), [p["port"] for p in r["ports"]]) for r in ps["ingress"]] == [
        (None, [4222]), ([{"podSelector": {"matchLabels": {"app.kubernetes.io/instance": "t"}}}], [4222])]
    narrowed = policies("--set", "networkPolicy.nats.from[0].ipBlock.cidr=203.0.113.0/24")["nats"]["spec"]
    assert narrowed["ingress"][0]["from"] == [{"ipBlock": {"cidr": "203.0.113.0/24"}}]
    assert [e["ports"][0]["port"] for e in ps["egress"]] == [53]  # NATS reaches nothing but DNS


def test_the_login_service_takes_nothing_without_the_admin_api():
    assert not policies()["auth"]["spec"]["ingress"]


def test_the_admin_api_only_from_the_vpn_and_the_console():
    ing = policies(*ADMIN, *CONSOLE_FULL)["auth"]["spec"]["ingress"]
    assert len(ing) == 1 and [p["port"] for p in ing[0]["ports"]] == [8443]
    assert ing[0]["from"][0] == {"ipBlock": {"cidr": "10.8.0.0/24"}}
    assert ing[0]["from"][1]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "choirbus-console"
    ing = policies(*ADMIN)["auth"]["spec"]["ingress"]
    assert len(ing[0]["from"]) == 1  # without the console only the VPN


def test_the_admin_api_needs_its_peers():
    err = fails("--set", "auth.directoryAdminGroup=admins", "--set", "auth.admin.enabled=true",
                "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=a",
                "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=b")
    assert "networkPolicy.adminFrom" in err


def test_console_and_bridge_register_only_from_the_ingress_controller():
    ps = policies(*CONSOLE_FULL)
    for comp, port in (("console", 8747), ("bridge", 8095)):
        (rule,) = ps[comp]["spec"]["ingress"]
        assert [p["port"] for p in rule["ports"]] == [port]
        assert rule["from"] == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "ingress-nginx"}}}]
    assert [p["port"] for r in ps["console"]["spec"]["ingress"] for p in r["ports"]] == [8747]  # metrics closed
    scraped = policies(*CONSOLE_FULL, "--set", "networkPolicy.console.metricsFrom[0].ipBlock.cidr=10.9.0.0/24")
    assert [p["port"] for r in scraped["console"]["spec"]["ingress"] for p in r["ports"]] == [8747, 8748]


def test_egress_is_dns_nats_and_what_the_values_name():
    ps = policies(*ADMIN, *CONSOLE_FULL)
    dns = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}}
    for comp in ("auth", "bridge", "console"):
        eg = ps[comp]["spec"]["egress"]
        assert eg[0]["to"] == [dns] and [p["port"] for p in eg[0]["ports"]] == [53, 53]
        assert eg[1]["to"][0]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "choirbus-nats"
    assert to_ports(ps["auth"]["spec"]["egress"])[2:] == [("any", [443])]      # Keycloak
    assert to_ports(ps["bridge"]["spec"]["egress"])[2:] == [("any", [443])]    # Mattermost
    assert to_ports(ps["console"]["spec"]["egress"])[2:] == [("any", [443]), ("peers", [8443])]
    narrowed = policies("--set", "networkPolicy.egress.mattermost.to[0].ipBlock.cidr=198.51.100.0/24",
                        "--set", "networkPolicy.egress.mattermost.ports={8065}")
    assert narrowed["bridge"]["spec"]["egress"][2] == {"to": [{"ipBlock": {"cidr": "198.51.100.0/24"}}],
                                                      "ports": [{"port": 8065, "protocol": "TCP"}]}


def test_a_nats_that_is_not_bundled_is_reached_by_the_values():
    ps = policies("--set", "nats.bundled=false")
    for comp in ("auth", "bridge"):
        assert to_ports(ps[comp]["spec"]["egress"])[1] == ("any", [4222])


# --- helm test ------------------------------------------------------------------------------

TEST_IMAGE = "example.invalid/nats-box@sha256:" + "9" * 64


def _test_pods():
    return [d for d in render("--set", f"tests.image={TEST_IMAGE}", "--set", "bridge.homes=alpha\\,beta")
            if d["kind"] == "Pod"]


def test_no_test_pod_without_an_image():
    assert not [d for d in render() if d["kind"] == "Pod"]


def test_the_test_image_is_pinned_by_digest():
    assert "tests.image: an image must be pinned by digest" in fails("--set", "tests.image=nats-box:latest")


def test_the_test_pods_connect_to_the_bundled_nats_by_default():
    pods = [d for d in render("--set", f"tests.image={TEST_IMAGE}", "--set", "auth.natsUrl=") if d["kind"] == "Pod"]
    assert pods and all("tls://t-nats:4222" in yaml.safe_dump(p) for p in pods)
    own = [d for d in render("--set", f"tests.image={TEST_IMAGE}", "--set", "tests.natsUrl=tls://other.example.test:4222")
           if d["kind"] == "Pod"]
    assert own and all("tls://other.example.test:4222" in yaml.safe_dump(p) for p in own)


def test_the_test_pods_start_with_the_tls_handshake():
    """The server has handshake_first: a client that waits for INFO first times out (#1158)."""
    for p in _test_pods():
        script = p["spec"]["containers"][0]["command"][2]
        lines = [ln for ln in script.splitlines() if "nats --server" in ln]
        assert lines and all("--tlsfirst" in ln for ln in lines), p["metadata"]["name"]
    # A plain nats:// address gets no --tlsfirst, which would force TLS.
    plain = [d for d in render("--set", f"tests.image={TEST_IMAGE}", "--set", "tests.natsUrl=nats://nats.example.test:4222")
             if d["kind"] == "Pod"]
    assert plain and all("--tlsfirst" not in p["spec"]["containers"][0]["command"][2] for p in plain)


def test_the_two_test_pods_are_helm_test_hooks():
    pods = {p["metadata"]["name"]: p for p in _test_pods()}
    assert sorted(pods) == ["t-test-jetstream-objects", "t-test-refuses-no-credential"]
    for p in pods.values():
        assert p["metadata"]["annotations"]["helm.sh/hook"] == "test"
        c = p["spec"]["containers"][0]
        assert c["image"] == TEST_IMAGE and c["securityContext"]["readOnlyRootFilesystem"]
        assert p["spec"]["securityContext"]["runAsNonRoot"] and p["spec"]["automountServiceAccountToken"] is False


def test_the_first_test_expects_the_refusal_and_reads_no_secret():
    p = {p["metadata"]["name"]: p for p in _test_pods()}["t-test-refuses-no-credential"]
    script = p["spec"]["containers"][0]["command"][2]
    assert "authorization violation" in script and "connected without a credential" in script
    assert "--nkey" not in script and all(v["name"] != "seed" for v in p["spec"]["volumes"])


def test_the_second_test_reads_the_streams_the_buckets_and_the_bridges_consumers():
    p = {p["metadata"]["name"]: p for p in _test_pods()}["t-test-jetstream-objects"]
    script = p["spec"]["containers"][0]["command"][2]
    # The INFO subjects the JetStream user holds; the CLI's `stream info` would need STREAM.NAMES (#1158).
    for want in ("STREAM.INFO.BUS'", "STREAM.INFO.PRESENCE'", "STREAM.INFO.STATS'", "STREAM.INFO.KV_BUS_BRIDGE'",
                 "STREAM.INFO.KV_BUS_BRIDGE_SEEN'", "CONSUMER.INFO.PRESENCE.bridge_presence'",
                 "CONSUMER.INFO.BUS.bridge_alpha'", "CONSUMER.INFO.BUS.bridge_beta'"):
        assert want in script, want
    assert "stream info" not in script and "consumer info" not in script
    # Every check stops the script itself: `sh -e` does not stop inside an && list.
    checks = [ln for ln in script.splitlines() if "req --raw" in ln]
    assert len(checks) == 8 and all("exit 1; }" in ln for ln in checks)
    # The reply is read: an error reply, a timeout or a missing right lacks "created".
    assert all("grep -q '\"created\"'" in ln for ln in checks)
    seed = next(v for v in p["spec"]["volumes"] if v["name"] == "seed")["secret"]
    assert seed["secretName"] == "choirbus-auth-keys" and seed["items"][0]["key"] == "js.seed"


# --- certificates by cert-manager (optional) ---------------------------------------------

CM_NATS = ["--set", "nats.tls.certManager.enabled=true", "--set", "nats.tls.certManager.issuerRef.name=ca",
           "--set", "nats.tls.secretName="]
CM_ADMIN = ["--set", "auth.admin.enabled=true", "--set", "auth.directoryAdminGroup=admins",
         "--set", "auth.admin.certManager.enabled=true", "--set", "auth.admin.certManager.issuerRef.name=ca"]


def certificates(docs):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "Certificate"}


def test_no_certificate_without_cert_manager():
    assert not certificates(render())


def test_nats_certificate_is_the_secret_the_pod_mounts():
    docs = render(*CM_NATS)
    certs = certificates(docs)
    cert = certs["t-nats-tls"]
    assert cert["spec"]["secretName"] == "t-nats-tls"
    assert "t-nats.default.svc" in cert["spec"]["dnsNames"]
    vols = of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["spec"]["volumes"]
    assert {v["name"]: v for v in vols}["tls"]["secret"]["secretName"] == "t-nats-tls"


def test_the_certificate_may_leave_the_in_cluster_names_out():
    """#1159: a public ACME issuer refuses <release>-nats and <release>-nats.<ns>.svc."""
    cert = certificates(render(*CM_NATS, "--set", "nats.tls.certManager.internalNames=false",
                               "--set", "nats.tls.certManager.dnsNames={nats.example.org}"))["t-nats-tls"]
    assert cert["spec"]["dnsNames"] == ["nats.example.org"]
    keep = certificates(render(*CM_NATS, "--set", "nats.tls.certManager.dnsNames={nats.example.org}"))["t-nats-tls"]
    assert keep["spec"]["dnsNames"] == ["t-nats", "t-nats.default.svc", "nats.example.org"]


def test_without_the_in_cluster_names_the_certificate_needs_a_name():
    err = fails(*CM_NATS, "--set", "nats.tls.certManager.internalNames=false")
    assert "nats.tls.certManager.dnsNames" in err


OFF = [*CM_NATS, "--set", "nats.tls.certManager.internalNames=false",
       "--set", "nats.tls.certManager.dnsNames={nats.example.org,nats2.example.org}"]


def test_without_the_in_cluster_names_the_services_dial_the_service_and_check_the_public_name():
    """Each service on the default address dials <release>-nats.<ns>.svc and checks the
    certificate against its first name: no hostAliases, no fixed ClusterIP."""
    docs = render(*OFF, *CONSOLE, "--set", "auth.natsUrl=", "--set", "bridge.natsUrl=",
                  "--set", "console.natsUrl=")
    for component, var in (("auth", "CB_AUTH"), ("bridge", "CB_BRIDGE"), ("console", "CB_CONSOLE")):
        env = env_of(docs, component)
        assert env[f"{var}_NATS_URL"] == "tls://t-nats.default.svc:4222", component
        assert env[f"{var}_NATS_TLS_NAME"] == "nats.example.org", component
        assert "hostAliases" not in of_kind(docs, "Deployment", component)["spec"]["template"]["spec"]


def test_a_service_with_its_own_nats_url_gets_no_tls_name_unless_one_is_set():
    docs = render(*OFF, "--set", "auth.natsUrl=")
    assert "CB_BRIDGE_NATS_TLS_NAME" not in env_of(docs, "bridge")   # its own natsUrl (lint values)
    assert auth_env(docs)["CB_AUTH_NATS_TLS_NAME"] == "nats.example.org"
    named = render(*OFF, "--set", "nats.tls.serverName=bus.example.org")
    assert auth_env(named)["CB_AUTH_NATS_TLS_NAME"] == "bus.example.org"
    assert env_of(named, "bridge")["CB_BRIDGE_NATS_TLS_NAME"] == "bus.example.org"
    # With the names in, the in-cluster address stays the default and no name is set.
    on = auth_env(render(*CM_NATS, "--set", "auth.natsUrl="))
    assert on["CB_AUTH_NATS_URL"] == "tls://t-nats:4222" and "CB_AUTH_NATS_TLS_NAME" not in on
    assert "CB_AUTH_NATS_TLS_NAME" in fails("--set", "auth.extraEnv.CB_AUTH_NATS_TLS_NAME=x")


def test_without_the_in_cluster_names_the_test_pods_need_a_name_the_certificate_holds():
    """The nats CLI has no TLS server name: the test pods never default to the Service."""
    image = ["--set", f"tests.image={TEST_IMAGE}"]
    assert "tests.natsUrl" in fails(*OFF, *image, "--set", "auth.natsUrl=")
    pods = [d for d in render(*OFF, *image, "--set", "auth.natsUrl=",
                              "--set", "tests.natsUrl=tls://nats.example.org:443") if d["kind"] == "Pod"]
    assert pods and all("tls://nats.example.org:443" in yaml.safe_dump(p) for p in pods)
    assert all("svc:4222" not in yaml.safe_dump(p) for p in pods)


def test_the_external_nats_port_is_a_value():
    """#1166: agents behind a firewall that lets only 443 out reach NATS on 443; the pod
    keeps 4222, so the network policy (on the pod's port) and the in-cluster Service stay."""
    def ports(docs: list[dict], name: str) -> list[dict]:
        return next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == name)["spec"]["ports"]
    default = render("--set", "nats.expose.type=LoadBalancer")
    assert ports(default, "t-nats-external") == [{"name": "nats", "port": 4222, "targetPort": "nats"}]
    docs = render("--set", "nats.expose.type=LoadBalancer", "--set", "nats.expose.port=443")
    assert ports(docs, "t-nats-external") == [{"name": "nats", "port": 443, "targetPort": "nats"}]
    assert ports(docs, "t-nats") == [{"name": "nats", "port": 4222, "targetPort": "nats"}]
    policy = next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "t-nats")
    assert {"port": 4222, "protocol": "TCP"} in policy["spec"]["ingress"][0]["ports"]
    assert "nats.expose.port" in fails("--set", "nats.expose.type=LoadBalancer", "--set", "nats.expose.port=0")


WS = ("--set", "nats.websocket.enabled=true",
      "--set", "nats.websocket.from[0].namespaceSelector.matchLabels.kubernetes\\.io/metadata\\.name=gw")
WS_ROUTE = (*WS, "--set", "nats.websocket.route.enabled=true",
            "--set", "nats.websocket.route.parentRefs[0].name=apps",
            "--set", "nats.websocket.route.parentRefs[0].namespace=gw",
            "--set", "nats.websocket.route.parentRefs[0].sectionName=https-0",
            "--set", "nats.websocket.route.hostnames[0]=nats.apps.example.org")


def _nats_conf(docs: list[dict]) -> str:
    return of_kind(docs, "ConfigMap", "nats")["data"]["nats-server.conf"]


def _nats_policy(docs: list[dict]) -> dict:
    return next(d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "t-nats")


def test_without_websocket_nothing_changes():
    """nats.websocket off (the default): no listener, no port, no rule, no route."""
    docs = render()
    assert "websocket" not in _nats_conf(docs)
    assert [p["name"] for p in of_kind(docs, "Service", "nats")["spec"]["ports"]] == ["nats"]
    ports = of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["spec"]["containers"][0]["ports"]
    assert ports == [{"name": "nats", "containerPort": 4222}]
    assert all(r["ports"] == [{"port": 4222, "protocol": "TCP"}] for r in _nats_policy(docs)["spec"]["ingress"])
    assert not [d for d in docs if d["kind"] == "HTTPRoute"]


def test_the_websocket_listener_sits_behind_the_gateway():
    """ADR-033 point 7, amended 2026-12-17: a WebSocket listener without TLS on 8080, reached only
    by the gateway's peers; 4222 keeps TLS; it works without the external LoadBalancer."""
    docs = render(*WS_ROUTE)
    conf = _nats_conf(docs)
    assert "websocket {\n  port: 8080\n  no_tls: true\n}" in conf
    assert "handshake_first: true" in conf          # 4222 stays TLS
    assert {"name": "websocket", "port": 8080, "targetPort": "websocket"} in of_kind(docs, "Service", "nats")["spec"]["ports"]
    c = of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["spec"]["containers"][0]
    assert {"name": "websocket", "containerPort": 8080} in c["ports"]
    assert not [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "t-nats-external"]
    (rule,) = [r for r in _nats_policy(docs)["spec"]["ingress"] if {"port": 8080, "protocol": "TCP"} in r["ports"]]
    assert rule["from"] == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "gw"}}}]
    assert rule["ports"] == [{"port": 8080, "protocol": "TCP"}]
    (route,) = [d for d in docs if d["kind"] == "HTTPRoute"]
    assert route["apiVersion"] == "gateway.networking.k8s.io/v1"
    assert route["metadata"]["name"] == "t-nats-websocket"
    assert route["spec"]["parentRefs"] == [{"name": "apps", "namespace": "gw", "sectionName": "https-0"}]
    assert route["spec"]["hostnames"] == ["nats.apps.example.org"]
    assert route["spec"]["rules"] == [{"backendRefs": [{"name": "t-nats", "port": 8080}]}]
    # the route is optional: the listener without one (another gateway's own route)
    assert not [d for d in render(*WS) if d["kind"] == "HTTPRoute"]


def test_the_websocket_listener_needs_its_peers_and_the_route_its_gateway():
    """No TLS on 8080, so no rule that lets anyone in; a route needs its gateway and names."""
    assert "nats.websocket.from" in fails("--set", "nats.websocket.enabled=true")
    assert render("--set", "nats.websocket.enabled=true", "--set", "networkPolicy.enabled=false")
    assert "parentRefs" in fails(*WS, "--set", "nats.websocket.route.enabled=true",
                                 "--set", "nats.websocket.route.hostnames[0]=n.example.org")
    assert "hostnames" in fails(*WS, "--set", "nats.websocket.route.enabled=true",
                                "--set", "nats.websocket.route.parentRefs[0].name=apps")
    assert "needs nats.websocket.enabled" in fails("--set", "nats.websocket.route.enabled=true")


def test_cert_manager_needs_an_issuer():
    err = fails("--set", "nats.tls.certManager.enabled=true", "--set", "nats.tls.secretName=")
    assert "issuerRef.name" in err


def test_the_reloader_watches_the_certificate_too():
    c = of_kind(render(*CM_NATS), "StatefulSet", "nats")["spec"]["template"]["spec"]["containers"][1]
    assert c["args"].count("-config") == 3 and "/etc/nats/tls/tls.crt" in c["args"]
    assert {"name": "tls", "mountPath": "/etc/nats/tls", "readOnly": True} in c["volumeMounts"]


def test_admin_certificate_feeds_the_login_service_and_the_console_ca():
    docs = render(*CM_ADMIN, "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24", *CONSOLE,
                  "--set", "console.directoryApi=https://t-auth:8443")
    assert "t-auth-admin-tls" in certificates(docs)
    projected = of_kind(docs, "Deployment", "auth")["spec"]["template"]["spec"]["volumes"][0]["projected"]["sources"]
    secrets = {(s["secret"]["name"], s["secret"]["items"][0]["key"]) for s in projected}
    assert ("t-auth-admin-tls", "tls.crt") in secrets and ("t-auth-admin-tls", "tls.key") in secrets
    console = of_kind(docs, "Deployment", "console")["spec"]["template"]["spec"]["volumes"][1]["projected"]["sources"]
    assert {(s["secret"]["name"], s["secret"]["items"][0]["key"]) for s in console} >= {("t-auth-admin-tls", "ca.crt")}


def test_the_lab_example_renders_with_the_services_and_no_nats():
    """deploy/helm/values-lab.example.yaml is a working starting point: its placeholders render, the
    old NATS stays (nothing of NATS is rendered), the marker is on and it holds no secret value."""
    example = CHART.parent / "values-lab.example.yaml"
    # the placeholders of the digests are no digest: the chart refuses them, so the test fills in the
    # four an operator has to (the init image and the three services)
    sha = "sha256:" + "0" * 64
    docs = render(
        "--set", f"secretMounts.initImage=example.invalid/shell@{sha}",
        "--set", f"auth.image.digest={sha}", "--set", f"bridge.image.digest={sha}",
        "--set", f"console.image.digest={sha}",
        "--set", f"console.extraContainers[0].image=example.invalid/scrape@{sha}",
        "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24", values=example,
    )
    kinds = {(d["kind"], d["metadata"]["labels"]["app.kubernetes.io/name"]) for d in docs}
    assert ("Deployment", "choirbus-auth") in kinds and ("Deployment", "choirbus-bridge") in kinds
    assert ("Deployment", "choirbus-console") in kinds and ("Ingress", "choirbus-console") in kinds
    assert not [d for d in docs if d["metadata"]["labels"]["app.kubernetes.io/name"] == "choirbus-nats"]
    assert auth_env(docs)["CB_AUTH_DIRECTORY_IMPORTED"] == "true"
    text = example.read_text()
    assert "seed:" not in text.replace(".seed", "") and "token:" not in text.replace(".token", "")


def test_the_init_image_must_be_pinned_by_digest():
    err = fails("--set", "secretMounts.initImage=busybox:latest")
    assert "secretMounts.initImage" in err and "pinned by digest" in err


def test_a_digest_that_is_not_sha256_hex_stops_the_render():
    for bad in ("", "latest", "sha256:abc", "sha256:" + "G" * 64):
        err = fails("--set", f"auth.image.digest={bad}")
        assert "auth.image" in err and "pinned by digest" in err


def test_an_init_image_that_is_only_a_digest_stops_the_render():
    # the check is anchored at the start: a bare "@sha256:<64 hex>" names no repository
    err = fails("--set", "secretMounts.initImage=@sha256:" + "a" * 64)
    assert "secretMounts.initImage" in err and "pinned by digest" in err


def test_extra_env_names_must_be_plain_names():
    # a trailing space would render unquoted after the chart's own entry and win; a newline
    # would inject YAML
    for bad in ("CB_AUTH_NATS_URL ", "A\nB", "1X", "a-b"):
        err = fails("--set-json", 'auth.extraEnv={"%s":"x"}' % bad.replace("\n", "\\n"))
        assert "not an environment variable name" in err


def test_the_nats_and_reloader_images_must_be_pinned_by_digest():
    err = fails("--set", "nats.image=nats:2.15.3-alpine")
    assert "nats.image" in err and "pinned by digest" in err
    err = fails("--set", "nats.reloader.image=natsio/nats-server-config-reloader:latest")
    assert "nats.reloader.image" in err and "pinned by digest" in err


def test_the_test_pods_image_must_be_pinned_by_digest():
    err = fails("--set", "tests.image=natsio/nats-box:latest")
    assert "tests.image" in err and "pinned by digest" in err
    err = fails("--set", "tests.image=natsio/nats-box@sha256:abc")
    assert "tests.image" in err and "pinned by digest" in err


def test_the_test_pods_have_a_policy_of_their_own_with_dns_and_nats_only():
    sha = "sha256:" + "0" * 64
    docs = render("--set", f"tests.image=natsio/nats-box@{sha}",
                  "--set", "tests.ca.name=ca", "--set", "tests.ca.key=ca.pem",
                  "--set", "auth.secrets.jsSeed.name=s", "--set", "auth.secrets.jsSeed.key=k")
    (np,) = [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "t-test"]
    assert np["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert np["spec"]["ingress"] == []
    ports = {p["port"] for rule in np["spec"]["egress"] for p in rule["ports"]}
    assert ports == {53, 4222}


def test_the_nats_load_balancer_takes_source_ranges():
    docs = render("--set", "nats.expose.type=LoadBalancer",
                  "--set", "nats.expose.loadBalancerSourceRanges[0]=203.0.113.0/24")
    svc = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"].endswith("-nats-external")]
    assert svc and svc[0]["spec"]["loadBalancerSourceRanges"] == ["203.0.113.0/24"]


# --- what a pod takes beyond the chart's own (the lab moves onto the chart with values only) ---

EXTRA_CONSOLE = CONSOLE + PROXIES + METRICS + ["--set", "auth.consoleClientId=console", "--set", "auth.operatorGroup=ops"]
LAB = {
    "podLabels": {"app": "choirbus-x"},
    "podAnnotations": {"example.test/scrape": "false"},
    "hostAliases": [{"ip": "10.7.0.5", "hostnames": ["nats.example.test"]}],
    "dnsConfig": {"options": [{"name": "ndots", "value": "1"}]},
    "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": ["node-a"]}]}]}}},
    "nodeSelector": {"disk": "ssd"},
    "tolerations": [{"key": "dedicated", "operator": "Exists"}],
    "uid": 1234,
    "extraContainers": [{"name": "side", "image": "example.invalid/side@sha256:" + "5" * 64}],
    "extraVolumes": [{"name": "side-config", "configMap": {"name": "side"}}],
    "extraVolumeMounts": [{"name": "side-config", "mountPath": "/etc/side"}],
}
PER_SERVICE = {"console": {"strategy": {"type": "Recreate"}}}
SERVICES = ["auth", "bridge", "console"]


def lab_values(tmp_path: Path, **per_service: dict) -> Path:
    p = tmp_path / "lab.yaml"
    p.write_text(yaml.safe_dump({s: {**LAB, **PER_SERVICE.get(s, {}), **per_service.get(s, {})} for s in SERVICES}))
    return p


def pod(docs: list[dict], component: str) -> dict:
    return of_kind(docs, "Deployment", component)["spec"]["template"]


def test_without_the_new_values_no_pod_carries_them():
    for component in SERVICES:
        spec = pod(render(*EXTRA_CONSOLE), component)["spec"]
        for key in ("hostAliases", "dnsConfig", "affinity", "nodeSelector", "tolerations"):
            assert key not in spec, (component, key)
        assert len(spec["containers"]) == 1
        assert spec["securityContext"]["runAsUser"] == 65532
    strategies = {c: of_kind(render(*EXTRA_CONSOLE), "Deployment", c)["spec"].get("strategy") for c in SERVICES}
    assert strategies == {"auth": {"type": "Recreate"}, "bridge": {"type": "Recreate"}, "console": None}


def test_pod_values_reach_every_services_pod(tmp_path):
    docs = render(*EXTRA_CONSOLE, "-f", str(lab_values(tmp_path)))
    for component in SERVICES:
        t = pod(docs, component)
        spec = t["spec"]
        assert t["metadata"]["labels"]["app"] == "choirbus-x"
        assert t["metadata"]["annotations"]["example.test/scrape"] == "false"
        assert spec["hostAliases"] == LAB["hostAliases"] and spec["dnsConfig"] == LAB["dnsConfig"]
        assert spec["affinity"] == LAB["affinity"] and spec["nodeSelector"] == LAB["nodeSelector"]
        assert spec["tolerations"] == LAB["tolerations"]
        assert {spec["securityContext"][k] for k in ("runAsUser", "runAsGroup", "fsGroup")} == {1234}
        assert [c["name"] for c in spec["containers"]][1:] == ["side"]
        assert {"name": "side-config", "configMap": {"name": "side"}} in spec["volumes"]
        assert {"name": "side-config", "mountPath": "/etc/side"} in spec["containers"][0]["volumeMounts"]
        # the seeds stay where they were: the extras add, they replace nothing
        assert {"seeds"} <= {v["name"] for v in spec["volumes"]} or component == "console"


def test_the_selector_and_the_chart_labels_never_move(tmp_path):
    base = render(*EXTRA_CONSOLE)
    docs = render(*EXTRA_CONSOLE, "-f", str(lab_values(tmp_path)))
    for component in SERVICES:
        old, new = of_kind(base, "Deployment", component), of_kind(docs, "Deployment", component)
        assert new["spec"]["selector"] == old["spec"]["selector"]
        assert {k: v for k, v in new["spec"]["template"]["metadata"]["labels"].items() if k != "app"} \
            == old["spec"]["template"]["metadata"]["labels"]


def test_a_pod_label_or_annotation_cannot_replace_one_the_chart_sets(tmp_path):
    for label in ("app.kubernetes.io/name", "app.kubernetes.io/instance", "helm.sh/chart"):
        p = lab_values(tmp_path, auth={"podLabels": {label: "x"}})
        assert f"auth.podLabels: {label} is set by the chart" in fails(*EXTRA_CONSOLE, "-f", str(p))
    p = lab_values(tmp_path, auth={"podAnnotations": {"checksum/nats-config": "x"}})
    assert "auth.podAnnotations: checksum/nats-config is set by the chart" in fails(*EXTRA_CONSOLE, "-f", str(p))


def test_the_login_services_restart_annotation_stays_beside_the_podAnnotations(tmp_path):
    ann = pod(render(*EXTRA_CONSOLE, "-f", str(lab_values(tmp_path))), "auth")["metadata"]["annotations"]
    assert set(ann) == {"checksum/nats-config", "example.test/scrape"}


def test_only_the_console_takes_a_strategy(tmp_path):
    docs = render(*EXTRA_CONSOLE, "--set", "console.strategy.type=Recreate")
    assert of_kind(docs, "Deployment", "console")["spec"]["strategy"] == {"type": "Recreate"}
    for component in ("auth", "bridge"):
        assert of_kind(docs, "Deployment", component)["spec"]["strategy"] == {"type": "Recreate"}
        err = fails(*EXTRA_CONSOLE, "--set", f"{component}.strategy.type=RollingUpdate")
        assert f"{component}.strategy:" in err and "one instance" in err


def test_a_sidecar_image_is_pinned_by_digest(tmp_path):
    p = lab_values(tmp_path, console={"extraContainers": [{"name": "side", "image": "example.invalid/side:latest"}]})
    err = fails(*EXTRA_CONSOLE, "-f", str(p))
    assert "console.extraContainers[0].image" in err and "pinned by digest" in err
    p = lab_values(tmp_path, bridge={"extraContainers": [{"name": "side"}]})
    assert "bridge.extraContainers[0].image" in fails(*EXTRA_CONSOLE, "-f", str(p))


def test_the_restart_comment_comes_only_with_the_checksum(tmp_path):
    out = subprocess.run(["helm", "template", "t", str(CHART), "-f", str(LINT_VALUES),
                          "-f", str(lab_values(tmp_path)), "--set", "nats.bundled=false"],
                         check=True, capture_output=True, text=True).stdout
    assert "A changed NATS configuration restarts" not in out and "checksum/nats-config" not in out
    assert "example.test/scrape" in out
    out = subprocess.run(["helm", "template", "t", str(CHART), "-f", str(LINT_VALUES)],
                         check=True, capture_output=True, text=True).stdout
    assert "A changed NATS configuration restarts" in out


def test_the_metrics_page_listens_where_it_is_told_and_the_port_stays(tmp_path):
    assert env_of(render(*EXTRA_CONSOLE), "console")["CB_CONSOLE_METRICS_LISTEN_ADDR"] == "0.0.0.0:8748"
    env = env_of(render(*EXTRA_CONSOLE, "--set", "console.metrics.listenAddr=127.0.0.1:8748"), "console")
    assert env["CB_CONSOLE_METRICS_LISTEN_ADDR"] == "127.0.0.1:8748"
    assert "the port stays 8748" in fails(*EXTRA_CONSOLE, "--set", "console.metrics.listenAddr=127.0.0.1:9000")
    # the setting is the chart's, not extraEnv's
    assert "set by the chart" in fails(*EXTRA_CONSOLE, "--set", "console.extraEnv.CB_CONSOLE_METRICS_LISTEN_ADDR=x")


def test_the_example_lab_values_use_only_values_the_chart_has():
    lab = yaml.safe_load((ROOT / "deploy" / "helm" / "values-lab.example.yaml").read_text())
    have = yaml.safe_load((CHART / "values.yaml").read_text())
    for service in SERVICES:
        assert not set(lab[service]) - set(have[service]), service
    assert not set(lab["console"]["metrics"]) - set(have["console"]["metrics"])
    assert {"podLabels", "hostAliases", "dnsConfig"} <= set(lab["console"])


def containers(docs: list[dict], component: str, init: bool = False) -> dict:
    spec = pod(docs, component)["spec"]
    return {c["name"]: c for c in spec["initContainers" if init else "containers"]}


def test_probe_timings_are_values_for_every_component():
    docs = render(*EXTRA_CONSOLE)
    # unset: no timing rendered, the cluster's defaults
    for component, name in (("auth", "authd"), ("bridge", "bridged"), ("console", "console")):
        p = containers(docs, component)[name]["readinessProbe"]
        assert set(p) == {"httpGet"}, component
    assert "livenessProbe" not in containers(docs, "bridge")["bridged"]
    sets = ["--set", "console.probes.liveness.initialDelaySeconds=15,console.probes.liveness.periodSeconds=20,"
            "console.probes.readiness.periodSeconds=10,auth.probes.readiness.timeoutSeconds=3,"
            "bridge.probes.readiness.failureThreshold=5,nats.probes.readiness.periodSeconds=7"]
    docs = render(*EXTRA_CONSOLE, *sets)
    c = containers(docs, "console")["console"]
    assert c["livenessProbe"] == {"httpGet": {"path": "/livez", "port": "http"},
                                  "initialDelaySeconds": 15, "periodSeconds": 20}
    assert c["readinessProbe"]["periodSeconds"] == 10
    assert containers(docs, "auth")["authd"]["readinessProbe"]["timeoutSeconds"] == 3
    assert containers(docs, "bridge")["bridged"]["readinessProbe"]["failureThreshold"] == 5
    nats = of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["spec"]["containers"][0]
    assert nats["readinessProbe"]["periodSeconds"] == 7
    assert "not a probe setting" in fails(*EXTRA_CONSOLE, "--set", "console.probes.liveness.bogus=1")


def test_the_bridge_has_a_liveness_probe_only_when_asked():
    docs = render(*EXTRA_CONSOLE, "--set", "bridge.probes.liveness.periodSeconds=20")
    live = containers(docs, "bridge")["bridged"]["livenessProbe"]
    assert live == {"httpGet": {"path": "/healthz", "port": "http"}, "periodSeconds": 20}
    docs = render(*EXTRA_CONSOLE, "--set", "bridge.probes.liveness.path=/x")
    assert containers(docs, "bridge")["bridged"]["livenessProbe"] == {"httpGet": {"path": "/x", "port": "http"}}


def test_init_resources_and_size_limits_are_values():
    docs = render(*EXTRA_CONSOLE)
    for component in SERVICES:
        assert "resources" not in containers(docs, component, init=True)["seeds"]
        seeds = next(v for v in pod(docs, component)["spec"]["volumes"] if v["name"] == "seeds")
        assert seeds["emptyDir"] == {"medium": "Memory"}
    tmp = next(v for v in pod(docs, "console")["spec"]["volumes"] if v["name"] == "tmp")
    assert tmp["emptyDir"] == {}
    docs = render(*EXTRA_CONSOLE, "--set", "secretMounts.initResources.limits.memory=16Mi,"
                  "secretMounts.sizeLimit=1Mi,console.tmpSizeLimit=64Mi,nats.runSizeLimit=8Mi")
    for component in SERVICES:
        assert containers(docs, component, init=True)["seeds"]["resources"] == {"limits": {"memory": "16Mi"}}
        seeds = next(v for v in pod(docs, component)["spec"]["volumes"] if v["name"] == "seeds")
        assert seeds["emptyDir"] == {"medium": "Memory", "sizeLimit": "1Mi"}
    tmp = next(v for v in pod(docs, "console")["spec"]["volumes"] if v["name"] == "tmp")
    assert tmp["emptyDir"] == {"sizeLimit": "64Mi"}
    run = next(v for v in of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["spec"]["volumes"] if v["name"] == "run")
    assert run["emptyDir"] == {"sizeLimit": "8Mi"}


def test_the_bridge_console_url_can_be_left_empty():
    assert env_of(render(*EXTRA_CONSOLE), "bridge")["CB_BRIDGE_CONSOLE_URL"] == "https://c.example.test"
    env = env_of(render(*EXTRA_CONSOLE, "--set", "bridge.deriveConsoleUrl=false"), "bridge")
    assert "CB_BRIDGE_CONSOLE_URL" not in env
    env = env_of(render(*EXTRA_CONSOLE, "--set", "bridge.deriveConsoleUrl=false,bridge.consoleUrl=https://o.example.test"), "bridge")
    assert env["CB_BRIDGE_CONSOLE_URL"] == "https://o.example.test"


def test_the_console_needs_no_ca_secret_and_extra_env_still_refuses_the_file():
    assert "CB_CONSOLE_NATS_CA_FILE" not in env_of(render(*EXTRA_CONSOLE), "console")
    assert "set by the chart" in fails(*EXTRA_CONSOLE, "--set", "console.extraEnv.CB_CONSOLE_NATS_CA_FILE=/x")


def container(docs: list[dict], component: str) -> dict:
    return of_kind(docs, "Deployment" if component != "nats" else "StatefulSet", component)["spec"]["template"]["spec"]["containers"][0]


def test_probe_path_is_only_for_the_bridge_liveness():
    for comp in ("auth", "console", "bridge"):
        assert "is not a probe setting" in fails(*EXTRA_CONSOLE, "--set", f"{comp}.probes.readiness.path=/x")
    assert "is not a probe setting" in fails("--set", "auth.probes.liveness.path=/x")
    assert "is not a probe setting" in fails(*EXTRA_CONSOLE, "--set", "console.probes.liveness.path=/x")
    assert "is not a probe setting" in fails("--set", "nats.probes.readiness.path=/x")
    live = container(render("--set", "bridge.probes.liveness.path=/livez"), "bridge")["livenessProbe"]
    assert live["httpGet"]["path"] == "/livez"


def test_nats_has_no_liveness_probe_to_set():
    assert "nats.probes.liveness" in fails("--set", "nats.probes.liveness.periodSeconds=5")


@pytest.mark.parametrize("comp", ["auth", "bridge", "console", "nats"])
def test_null_probes_render_like_empty(comp):
    assert render(*EXTRA_CONSOLE, "--set", f"{comp}.probes=null") == render(*EXTRA_CONSOLE)


def test_probe_timings_must_be_numbers():
    assert "must be a number" in fails("--set-string", "auth.probes.readiness.periodSeconds=10")
    assert "must be a number" in fails("--set", "bridge.probes.readiness.timeoutSeconds=true")
    probe = container(render("--set", "auth.probes.readiness.periodSeconds=10"), "auth")["readinessProbe"]
    assert probe["periodSeconds"] == 10


# --- the DG-i pilot's findings (#1195) ----------------------------------------------------

def projected(docs: list[dict], component: str) -> dict[str, dict]:
    """The Secrets a component's init container copies: file name to {name, key}."""
    spec = of_kind(docs, "Deployment", component)["spec"]["template"]["spec"]
    vol = next(v for v in spec["volumes"] if v["name"] == "seeds-in")
    return {s["secret"]["items"][0]["path"]: {"name": s["secret"]["name"], "key": s["secret"]["items"][0]["key"]}
            for s in vol["projected"]["sources"]}


def test_a_private_ca_for_nats_is_trusted_by_default():
    """#1195: with the bundled NATS's certificate from cert-manager and the in-cluster names (a
    private CA issuer), the three services trust that Secret's ca.crt without a natsCa of their own;
    a value of their own wins, and a public issuer (internalNames: false) adds none."""
    docs = render(*CM_NATS, *CONSOLE)
    want = {"name": "t-nats-tls", "key": "ca.crt"}
    envs = {"auth": "CB_AUTH_NATS_CA_FILE", "bridge": "CB_BRIDGE_CA_FILE", "console": "CB_CONSOLE_NATS_CA_FILE"}
    for comp, env in envs.items():
        assert projected(docs, comp)["nats-ca.pem"] == want, comp
        assert env_of(docs, comp)[env] == "/run/choirbus/nats-ca.pem", comp
    own = render(*CM_NATS, "--set", "auth.natsCa.name=mine", "--set", "auth.natsCa.key=ca.pem")
    assert projected(own, "auth")["nats-ca.pem"] == {"name": "mine", "key": "ca.pem"}
    public = render(*CM_NATS, "--set", "nats.tls.certManager.internalNames=false",
                    "--set", "nats.tls.certManager.dnsNames[0]=nats.example.org")
    assert "nats-ca.pem" not in projected(public, "auth")
    assert "CB_AUTH_NATS_CA_FILE" not in auth_env(public)
    assert "nats-ca.pem" not in projected(render(), "auth")


def test_authd_dir_runs_inside_the_auth_pod():
    """#1195: kubectl exec ... -c authd -- authd dir init reaches the admin API on localhost: the
    certificate names localhost, its CA is mounted, and CB_AUTHD_DIR_API and _CA_FILE are set."""
    docs = render(*CM_ADMIN, "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24")
    assert "localhost" in certificates(docs)["t-auth-admin-tls"]["spec"]["dnsNames"]
    env = auth_env(docs)
    assert env["CB_AUTHD_DIR_API"] == "https://localhost:8443"
    assert env["CB_AUTHD_DIR_CA_FILE"] == "/run/choirbus/admin-ca.pem"
    assert projected(docs, "auth")["admin-ca.pem"] == {"name": "t-auth-admin-tls", "key": "ca.crt"}
    own = render("--set", "auth.admin.enabled=true", "--set", "auth.directoryAdminGroup=admins",
                 "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24",
                 "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=tls.crt",
                 "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=tls.key")
    # without its CA authd dir in the pod would fail TLS: neither name is set
    assert "CB_AUTHD_DIR_API" not in auth_env(own) and "CB_AUTHD_DIR_CA_FILE" not in auth_env(own)
    own_ca = render("--set", "auth.admin.enabled=true", "--set", "auth.directoryAdminGroup=admins",
                    "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=10.8.0.0/24",
                    "--set", "auth.admin.tlsCert.name=c", "--set", "auth.admin.tlsCert.key=tls.crt",
                    "--set", "auth.admin.tlsKey.name=c", "--set", "auth.admin.tlsKey.key=tls.key",
                    "--set", "auth.admin.ca.name=c", "--set", "auth.admin.ca.key=ca.crt")
    assert projected(own_ca, "auth")["admin-ca.pem"] == {"name": "c", "key": "ca.crt"}
    assert auth_env(own_ca)["CB_AUTHD_DIR_API"] == "https://localhost:8443"
    assert "CB_AUTHD_DIR_API" not in auth_env(render())


def test_homes_may_be_bound_to_mattermost_by_default():
    """#1195: without CB_AUTH_HOMES_BRIDGES a home with a bridge was refused (400); the chart runs
    the Mattermost bridge, so it allows that binding unless the list is emptied."""
    assert auth_env(render())["CB_AUTH_HOMES_BRIDGES"] == "mattermost"
    assert "CB_AUTH_HOMES_BRIDGES" not in auth_env(render("--set", "auth.homes.bridges=null"))
    err = fails("--set", "auth.extraEnv.CB_AUTH_HOMES_BRIDGES=mattermost")
    assert "CB_AUTH_HOMES_BRIDGES is set by the chart" in err


def nats_container(docs: list[dict]) -> dict:
    return of_kind(docs, "StatefulSet", "nats")["spec"]["template"]["spec"]["containers"][0]


def test_nats_readiness_asks_healthz_on_loopback_and_exposes_no_monitoring_port():
    # #1195: a TCP check on 4222 ends before the TLS handshake, and NATS logged
    # "TLS handshake error: EOF" at every probe
    docs = render()
    assert 'http: "127.0.0.1:8222"' in nats_conf()
    probe = nats_container(docs)["readinessProbe"]
    assert probe["exec"]["command"] == ["wget", "-q", "-T", "2", "-O", "/dev/null",
                                        "http://127.0.0.1:8222/healthz"]
    assert probe["timeoutSeconds"] == 3 and "tcpSocket" not in probe
    assert [p["containerPort"] for p in nats_container(docs)["ports"]] == [4222]
    for d in docs:
        if d["kind"] == "Service":
            assert 8222 not in [p.get("port") for p in d["spec"]["ports"]], d["metadata"]["name"]
            assert 8222 not in [p.get("targetPort") for p in d["spec"]["ports"]], d["metadata"]["name"]
        if d["kind"] == "NetworkPolicy":
            assert "8222" not in yaml.safe_dump(d), d["metadata"]["name"]
    probe = nats_container(render("--set", "nats.probes.readiness.timeoutSeconds=5"))["readinessProbe"]
    assert probe["timeoutSeconds"] == 5


def test_nats_readiness_can_go_back_to_tcp_for_an_image_without_wget():
    docs = render("--set", "nats.probes.readiness.tcp=true,nats.probes.readiness.periodSeconds=7")
    assert nats_container(docs)["readinessProbe"] == {"tcpSocket": {"port": "nats"}, "periodSeconds": 7}
    assert "8222" not in nats_conf("--set", "nats.probes.readiness.tcp=true")


# The admin API from outside the cluster (auth.admin.expose, #1075).
PEERED = [*CM_ADMIN, "--set", "networkPolicy.adminFrom[0].ipBlock.cidr=192.0.2.0/24"]
EXPOSE = [*PEERED, "--set", "auth.admin.expose.type=LoadBalancer"]
RANGES = "auth.admin.expose.loadBalancerSourceRanges[0]"
NO_POLICY = [*CM_ADMIN, "--set", "networkPolicy.enabled=false",
             "--set", "auth.admin.expose.type=LoadBalancer"]


def admin_service(docs: list[dict]) -> dict:
    (one,) = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"].endswith("-auth-admin")]
    return one


def test_admin_expose_none_is_the_render_without_the_value():
    def text(*extra: str) -> str:
        cmd = ["helm", "template", "t", str(CHART), "-f", str(LINT_VALUES), *extra]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout

    for base in ([], PEERED):
        plain = text(*base)
        assert "-auth-admin\n" not in plain.replace("-auth-admin-tls", "")
        assert text(*base, "--set", "auth.admin.expose.type=None") == plain
        assert text(*base, "--set", "auth.admin.expose=null") == plain


def test_admin_expose_only_adds_a_service_with_the_admin_port():
    before, after = render(*PEERED), render(*EXPOSE)
    svc = admin_service(after)
    assert [d for d in after if d != svc] == before
    spec = svc["spec"]
    assert spec["type"] == "LoadBalancer" and spec["externalTrafficPolicy"] == "Local"
    assert spec["ports"] == [{"name": "admin", "port": 443, "targetPort": "admin"}]
    (auth,) = [d for d in after if d["kind"] == "Service" and d["metadata"]["name"] == "t-auth"]
    assert spec["selector"] == auth["spec"]["selector"]
    assert "loadBalancerSourceRanges" not in spec and "annotations" not in svc["metadata"]


def test_admin_expose_port_annotations_labels_and_ranges():
    svc = admin_service(render(*EXPOSE, "--set", "auth.admin.expose.port=9443",
                               "--set", "auth.admin.expose.annotations.example=yes-please",
                               "--set", "auth.admin.expose.labels.team=ops",
                               "--set", f"{RANGES}=192.0.2.0/24"))
    assert svc["spec"]["ports"] == [{"name": "admin", "port": 9443, "targetPort": "admin"}]
    assert svc["metadata"]["annotations"] == {"example": "yes-please"}
    assert svc["metadata"]["labels"]["team"] == "ops"
    assert svc["metadata"]["labels"]["app.kubernetes.io/name"] == "choirbus-auth"
    assert svc["spec"]["loadBalancerSourceRanges"] == ["192.0.2.0/24"]


def test_admin_expose_lets_admin_from_in_on_the_pods_port():
    np = of_kind(render(*EXPOSE), "NetworkPolicy")
    (rule,) = np["spec"]["ingress"]
    assert {"ipBlock": {"cidr": "192.0.2.0/24"}} in rule["from"]
    assert rule["ports"] == [{"port": 8443, "protocol": "TCP"}]


def test_admin_expose_without_policies_takes_source_ranges():
    svc = admin_service(render(*NO_POLICY, "--set", f"{RANGES}=2001:db8::/32"))
    assert svc["spec"]["loadBalancerSourceRanges"] == ["2001:db8::/32"]
    assert "loadBalancerSourceRanges: required" in fails(*NO_POLICY)


def test_admin_expose_needs_the_admin_api():
    assert "the admin API is off" in fails("--set", "auth.admin.expose.type=LoadBalancer")


def test_admin_expose_with_policies_needs_admin_from():
    err = fails(*CM_ADMIN, "--set", "auth.admin.expose.type=LoadBalancer",
                "--set", f"{RANGES}=192.0.2.0/24")
    assert "networkPolicy.adminFrom" in err


@pytest.mark.parametrize("kind", ["ExternalName", "NodePort", "ClusterIP", "loadbalancer"])
def test_admin_expose_refuses_other_types(kind: str):
    assert "None or LoadBalancer" in fails(*PEERED, "--set", f"auth.admin.expose.type={kind}")


@pytest.mark.parametrize("port", ["0", "65536", "-1", "https"])
def test_admin_expose_refuses_a_port_out_of_range(port: str):
    assert "auth.admin.expose.port" in fails(*EXPOSE, "--set", f"auth.admin.expose.port={port}")


@pytest.mark.parametrize("cidr", ["0.0.0.0/0", "::/0", "192.0.2.1/0", "2001:db8::1/0", "192.0.2.0/00"])
def test_admin_expose_refuses_everyone(cidr: str):
    ranges = ["--set-string", f"{RANGES}={cidr}"]
    assert "loadBalancerSourceRanges" in fails(*EXPOSE, *ranges)
    assert "loadBalancerSourceRanges" in fails(*NO_POLICY, *ranges)
    # Beside a narrow one too, in either place.
    assert "loadBalancerSourceRanges" in fails(
        *EXPOSE, "--set", f"{RANGES}=192.0.2.0/24",
        "--set-string", f"auth.admin.expose.loadBalancerSourceRanges[1]={cidr}")
    assert "networkPolicy.adminFrom" in fails(
        *EXPOSE, "--set-string", f"networkPolicy.adminFrom[1].ipBlock.cidr={cidr}")


@pytest.mark.parametrize("label", ["app.kubernetes.io/name", "app.kubernetes.io/instance", "helm.sh/chart"])
def test_admin_expose_refuses_the_charts_labels(label: str, tmp_path: Path):
    p = tmp_path / "labels.yaml"
    p.write_text(yaml.safe_dump({"auth": {"admin": {"expose": {"labels": {label: "x"}}}}}))
    assert f"auth.admin.expose.labels: {label} is set by the chart" in fails(*EXPOSE, "-f", str(p))


def test_admin_expose_node_ports_only_behind_the_policies():
    key = "auth.admin.expose.allocateLoadBalancerNodePorts"
    ranges = ["--set", f"{RANGES}=192.0.2.0/24"]
    assert "allocateLoadBalancerNodePorts" not in admin_service(render(*EXPOSE))["spec"]
    off = admin_service(render(*NO_POLICY, *ranges))["spec"]
    assert off["allocateLoadBalancerNodePorts"] is False
    # A load balancer that needs node ports says so.
    on = admin_service(render(*NO_POLICY, *ranges, "--set", f"{key}=true"))["spec"]
    assert "allocateLoadBalancerNodePorts" not in on
    none = admin_service(render(*EXPOSE, "--set", f"{key}=false"))["spec"]
    assert none["allocateLoadBalancerNodePorts"] is False
    assert "true, false or empty" in fails(*EXPOSE, "--set-string", f"{key}=false")


# --- metrics pages and the NATS exporter (ADR-044, #1406): off by default --------------------

PEER = {"ipBlock": {"cidr": "10.9.0.0/24"}}
PAGES = {"auth": ("CB_AUTH_METRICS_LISTEN_ADDR", ":8081", 8081),
         "bridge": ("CB_BRIDGE_METRICS_LISTEN_ADDR", "0.0.0.0:8096", 8096)}


def scraped(who: str) -> list[str]:
    switch = "nats.exporter.enabled" if who == "nats" else f"{who}.metrics.enabled"
    return ["--set", f"{switch}=true", "--set", f"networkPolicy.{who}.metricsFrom[0].ipBlock.cidr=10.9.0.0/24"]


def workload(docs: list[dict], who: str) -> dict:
    return of_kind(docs, "StatefulSet" if who == "nats" else "Deployment", who)["spec"]["template"]["spec"]


def container_ports(docs: list[dict], who: str) -> list[int]:
    return [p["containerPort"] for c in workload(docs, who)["containers"] for p in c.get("ports", [])]


def service_ports(docs: list[dict], who: str) -> list[int]:
    return [p["port"] for p in of_kind(docs, "Service", who)["spec"]["ports"]]


def ingress_from(docs: list[dict], who: str, port: int) -> list[list[dict] | None]:
    spec = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy"
                and d["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == f"choirbus-{who}")
    return [r.get("from") for r in spec["ingress"] or [] if port in [p["port"] for p in r["ports"]]]


def test_no_metrics_page_and_no_exporter_by_default():
    docs = render()
    for who, port in (("auth", 8081), ("bridge", 8096), ("nats", 7777)):
        assert port not in container_ports(docs, who) + service_ports(docs, who)
        assert ingress_from(docs, who, port) == []
    for who, (name, _, _) in PAGES.items():
        assert name not in env_of(docs, who)
    assert [c["name"] for c in workload(docs, "nats")["containers"]] == ["nats", "reloader"]
    # A peer list alone opens nothing.
    docs = render("--set", "networkPolicy.auth.metricsFrom[0].ipBlock.cidr=10.9.0.0/24")
    assert ingress_from(docs, "auth", 8081) == []


@pytest.mark.parametrize("who", PAGES)
def test_a_services_metrics_page_listens_and_only_its_peers_reach_it(who):
    name, addr, port = PAGES[who]
    docs = render(*scraped(who))
    assert env_of(docs, who)[name] == addr
    assert port in container_ports(docs, who) and port in service_ports(docs, who)
    assert ingress_from(docs, who, port) == [[PEER]]
    (other,) = set(PAGES) - {who}
    assert PAGES[other][2] not in container_ports(docs, other)


def test_the_metrics_page_leaves_the_admin_api_rule_alone():
    docs = render(*ADMIN, *scraped("auth"))
    assert ingress_from(docs, "auth", 8081) == [[PEER]]
    assert ingress_from(docs, "auth", 8443) == [[{"ipBlock": {"cidr": "10.8.0.0/24"}}]]


@pytest.mark.parametrize("who", ["auth", "bridge", "nats"])
def test_metrics_need_their_peers_while_policies_are_on(who):
    switch = scraped(who)[:2]
    assert f"networkPolicy.{who}.metricsFrom" in fails(*switch)
    render(*switch, "--set", "networkPolicy.enabled=false")


@pytest.mark.parametrize("who", PAGES)
def test_the_metrics_address_is_the_charts_own_setting(who):
    name = PAGES[who][0]
    assert f"{name} is set by the chart" in fails("--set", f"{who}.extraEnv.{name}=:9")


def test_the_exporter_reads_totals_and_streams_and_nothing_that_names_agents():
    docs = render(*scraped("nats"))
    c = next(c for c in workload(docs, "nats")["containers"] if c["name"] == "exporter")
    assert c["args"] == ["-varz", "-jsz=streams", "-port=7777", "http://127.0.0.1:8222"]
    assert re.fullmatch(r"natsio/prometheus-nats-exporter:[\w.]+@sha256:[0-9a-f]{64}", c["image"])
    assert c["securityContext"]["runAsUser"] == 65533  # not the server's: the process namespace is shared
    assert "volumeMounts" not in c and "readinessProbe" not in c and "livenessProbe" not in c
    assert 7777 in container_ports(docs, "nats") and 7777 in service_ports(docs, "nats")
    assert ingress_from(docs, "nats", 7777) == [[PEER]]
    assert not any(p["port"] == 8222 for d in docs if d["kind"] == "Service" for p in d["spec"]["ports"])


def test_the_external_nats_service_never_carries_the_exporter():
    docs = render(*scraped("nats"), "--set", "nats.expose.type=LoadBalancer")
    (ext,) = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "t-nats-external"]
    assert [p["port"] for p in ext["spec"]["ports"]] == [4222]


def test_the_exporter_writes_the_monitoring_port_also_with_the_tcp_probe():
    tcp = ["--set", "nats.probes.readiness.tcp=true"]
    assert "127.0.0.1:8222" not in nats_conf(*tcp)
    assert 'http: "127.0.0.1:8222"' in nats_conf(*tcp, *scraped("nats"))


def test_the_exporter_image_is_pinned_by_digest():
    err = fails(*scraped("nats"), "--set", "nats.exporter.image=natsio/prometheus-nats-exporter:latest")
    assert "nats.exporter.image" in err and "pinned by digest" in err


def test_the_exporter_without_the_charts_nats_stops_the_render():
    err = fails("--set", "nats.bundled=false", "--set", "nats.exporter.enabled=true")
    assert "nats.exporter.enabled" in err and "nats.bundled" in err


# --- scrape objects, alert rules, dashboard (ADR-044) ---------------------------------------

EVERY_PAGE = ("--set", "auth.metrics.enabled=true", "--set-json", 'networkPolicy.auth.metricsFrom=[{"podSelector":{}}]',
         "--set", "bridge.metrics.enabled=true", "--set-json", 'networkPolicy.bridge.metricsFrom=[{"podSelector":{}}]',
         "--set", "nats.exporter.enabled=true", "--set-json", 'networkPolicy.nats.metricsFrom=[{"podSelector":{}}]')
CONSOLE_PAGE = (*CONSOLE, *METRICS, "--set-json", 'networkPolicy.console.metricsFrom=[{"podSelector":{}}]')
SCRAPE = ("--set", "monitoring.scrape.enabled=true")
RULES = ("--set", "monitoring.rules.enabled=true")
DASHBOARD = ("--set", "monitoring.dashboard.enabled=true")
MONITORING_KINDS = {"ServiceMonitor", "VMServiceScrape", "PrometheusRule", "VMRule"}


def _rules(*extra: str) -> list[dict]:
    (obj,) = [d for d in render(*extra, *RULES) if d["kind"] in ("PrometheusRule", "VMRule")]
    (group,) = obj["spec"]["groups"]
    return group["rules"]


def _dashboard(*extra: str) -> dict:
    (cm,) = [d for d in render(*extra, *DASHBOARD)
             if d["kind"] == "ConfigMap" and d["metadata"]["labels"].get("grafana_dashboard") == "1"
             and "choirbus.json" in d["data"]]
    return json.loads(cm["data"]["choirbus.json"])


def test_monitoring_is_off_by_default_also_with_every_page_on():
    docs = render(*EVERY_PAGE, *CONSOLE_PAGE)
    assert not MONITORING_KINDS & {d["kind"] for d in docs}
    assert not [d for d in docs if "grafana_dashboard" in d["metadata"].get("labels", {})]


@pytest.mark.parametrize(("kind", "scrape", "rule", "api"), [
    ("prometheus-operator", "ServiceMonitor", "PrometheusRule", "monitoring.coreos.com/v1"),
    ("victoriametrics", "VMServiceScrape", "VMRule", "operator.victoriametrics.com/v1beta1"),
])
def test_the_kind_value_names_the_objects(kind, scrape, rule, api):
    docs = render(*EVERY_PAGE, *CONSOLE_PAGE, *SCRAPE, *RULES, "--set", f"monitoring.kind={kind}",
                  "--set", "monitoring.scrape.console=true")
    ours = [d for d in docs if d["kind"] in MONITORING_KINDS]
    assert sorted(d["kind"] for d in ours) == sorted([scrape] * 4 + [rule])
    assert {d["apiVersion"] for d in ours} == {api}


def test_each_scrape_object_selects_one_service_with_the_port():
    docs = render(*EVERY_PAGE, *CONSOLE_PAGE, *SCRAPE, "--set", "monitoring.scrape.console=true")
    services = [d for d in docs if d["kind"] == "Service"]
    for monitor in (d for d in docs if d["kind"] == "ServiceMonitor"):
        want = monitor["spec"]["selector"]["matchLabels"].items()
        hit = [s for s in services if want <= s["metadata"]["labels"].items()
               and any(p["name"] == "metrics" for p in s["spec"]["ports"])]
        assert len(hit) == 1, monitor["metadata"]["name"]


def test_the_consoles_scrape_is_its_own_switch_and_sends_the_token():
    off = render(*EVERY_PAGE, *CONSOLE_PAGE, *SCRAPE)
    assert "t-console" not in [d["metadata"]["name"] for d in off if d["kind"] == "ServiceMonitor"]
    for kind, key in (("prometheus-operator", "authorization"), ("victoriametrics", "bearerTokenSecret")):
        docs = render(*CONSOLE_PAGE, *SCRAPE, "--set", "monitoring.scrape.console=true",
                      "--set", f"monitoring.kind={kind}")
        (monitor,) = [d for d in docs if d["kind"] in MONITORING_KINDS]
        endpoint = monitor["spec"]["endpoints"][0]
        secret = endpoint[key].get("credentials", endpoint[key])
        assert secret["name"] and secret["key"]


@pytest.mark.parametrize(("extra", "says"), [
    ((*SCRAPE,), "needs a metrics page"),
    ((*RULES,), "needs a metrics page"),
    ((*DASHBOARD,), "needs a metrics page"),
    ((*EVERY_PAGE, *RULES, "--set", "monitoring.kind=prometheus"), "monitoring.kind"),
    ((*EVERY_PAGE, *SCRAPE, "--set", "monitoring.scrape.console=true"), "monitoring.scrape.console needs"),
    ((*CONSOLE, *METRICS, *SCRAPE, "--set", "monitoring.scrape.console=true"),
     "networkPolicy.console.metricsFrom"),
    ((*CONSOLE_PAGE, *SCRAPE, "--set", "monitoring.scrape.console=true",
      "--set", "console.metrics.listenAddr=127.0.0.1:8748"), "inside the pod"),
])
def test_monitoring_values_that_cannot_work_stop_the_render(extra, says):
    assert says in fails(*extra)


def test_nine_alerts_each_with_a_sentence_and_no_job_label():
    rules = _rules(*EVERY_PAGE, *CONSOLE_PAGE)
    assert len({r["alert"] for r in rules}) == 9
    for r in rules:
        assert r["annotations"]["summary"].endswith("."), r["alert"]
        assert "job" not in r["expr"]


def test_rules_cover_only_the_pages_that_are_on():
    exprs = " ".join(r["expr"] for r in _rules("--set", "bridge.metrics.enabled=true", "--set-json",
                                               'networkPolicy.bridge.metricsFrom=[{"podSelector":{}}]'))
    assert "choirbus_bridge_" in exprs
    assert "choirbus_auth_" not in exprs and "jetstream_" not in exprs and "choirbus_console_" not in exprs


def test_the_stream_rule_needs_no_exporter_and_leaves_out_the_four():
    (rule,) = [r for r in _rules("--set", "auth.metrics.enabled=true", "--set-json",
                                 'networkPolicy.auth.metricsFrom=[{"podSelector":{}}]')
               if r["alert"] == "ChoirbusStreamFull"]
    kept = '{stream!~"ASKCARDS|TRUST|KEYS|PROMPTS"}'
    assert rule["expr"] == (f"choirbus_auth_stream_bytes{kept} / choirbus_auth_stream_limit_bytes{kept} > 0.85")


def test_thresholds_are_values():
    rules = _rules(*EVERY_PAGE, "--set", "monitoring.rules.thresholds.streamFullRatio=0.5",
                   "--set", "monitoring.rules.thresholds.keycloakDownFor=1m")
    by_name = {r["alert"]: r for r in rules}
    assert by_name["ChoirbusStreamFull"]["expr"].endswith("> 0.5")
    assert by_name["ChoirbusKeycloakDown"]["for"] == "1m"


def test_the_dashboard_has_no_texts_and_only_the_tiles_of_pages_that_are_on():
    all_on = _dashboard(*EVERY_PAGE, *CONSOLE_PAGE)
    assert not [p for p in all_on["panels"] if "description" in p or p["type"] == "text" or "choirbusPage" in p]
    stats = [p["title"] for p in all_on["panels"] if p["type"] == "stat"]
    assert stats == ["Login service", "Keycloak", "NATS", "Bridge", "Console"]
    bridge = _dashboard("--set", "bridge.metrics.enabled=true", "--set-json",
                        'networkPolicy.bridge.metricsFrom=[{"podSelector":{}}]')
    assert [p["title"] for p in bridge["panels"]] == [
        "Status", "Bridge", "Bridge and asks", "Oldest undelivered post", "Stuck homes"]


RULES_TEST = Path(__file__).with_name("rules_test.yaml")
TILE_TEST = Path(__file__).with_name("tile_test.yaml")
needs_promtool = pytest.mark.skipif(shutil.which("promtool") is None, reason="promtool is not installed")


def _operator_rules() -> dict:
    """The PrometheusRule's spec with every metrics page on."""
    (obj,) = [d for d in render(*EVERY_PAGE, *CONSOLE_PAGE, *RULES) if d["kind"] == "PrometheusRule"]
    return obj["spec"]


def test_every_alert_has_a_case_that_fires_and_one_that_stays_quiet():
    """Holds rules_test.yaml to the rendered rules also where promtool is not installed."""
    rules = [r for g in _operator_rules()["groups"] for r in g["rules"]]
    fired: list[tuple] = []
    quiet = set()
    for t in yaml.safe_load(RULES_TEST.read_text())["tests"]:
        for case in t["alert_rule_test"]:
            quiet |= set() if case["exp_alerts"] else {case["alertname"]}
            fired += [(case["alertname"], e["exp_labels"]["severity"], e["exp_labels"].get("cause"),
                       e["exp_annotations"]["summary"])
                      for e in case["exp_alerts"]]
    # every rule fires in some case (the bridge's three differ by cause), no case expects another text
    assert set(fired) == {(r["alert"], r["labels"]["severity"], r["labels"].get("cause"), r["annotations"]["summary"])
                          for r in rules}
    assert quiet == {r["alert"] for r in rules}


@needs_promtool
def test_promtool_checks_and_tests_the_rules(tmp_path):
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump(_operator_rules()))
    shutil.copy(RULES_TEST, tmp_path / "rules_test.yaml")
    for args in (["check", "rules", "--lint-fatal", "rules.yaml"], ["test", "rules", "rules_test.yaml"]):
        r = subprocess.run(["promtool", *args], cwd=tmp_path, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr


def test_the_tile_test_asks_for_the_dashboards_expression():
    expr = _bridge_tile(_dashboard(*EVERY_PAGE))["targets"][0]["expr"]
    asked = {q["expr"] for t in yaml.safe_load(TILE_TEST.read_text())["tests"] for q in t["promql_expr_test"]}
    assert asked == {expr}


@needs_promtool
def test_promtool_reads_the_bridge_tile_as_down_ok_or_stuck():
    r = subprocess.run(["promtool", "test", "rules", str(TILE_TEST)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def _bridge_tile(dashboard: dict) -> dict:
    (tile,) = [p for p in dashboard["panels"] if p["type"] == "stat" and p["title"] == "Bridge"]
    return tile


def _tile_value(expr: str, nats: int, mattermost: int, failed: int, stuck: int) -> int:
    """The Bridge tile's expression worked out for one set of the bridge's numbers."""
    for promql, plain in (("min(choirbus_bridge_connected)", str(min(nats, mattermost))),
                          ("max(choirbus_bridge_homes_stuck)", str(stuck)),
                          ("max(choirbus_bridge_failed)", str(failed)),
                          ("== bool", "=="), ("> bool", ">"), ("or vector(0)", "")):
        expr = expr.replace(promql, plain)
    return int(eval(expr, {"__builtins__": {}}))  # noqa: S307 - the chart's own arithmetic


@pytest.mark.parametrize(("numbers", "text", "color"), [
    ((1, 1, 0, 0), "OK", "green"),
    ((1, 1, 0, 3), "STUCK", "orange"),
    ((0, 1, 0, 0), "DOWN", "red"),
    ((1, 0, 0, 2), "DOWN", "red"),
    ((1, 1, 1, 0), "DOWN", "red"),
    ((1, 1, 1, 2), "DOWN", "red"),
])
def test_the_bridge_tile_tells_stuck_homes_from_a_bridge_that_is_down(numbers, text, color):
    tile = _bridge_tile(_dashboard(*EVERY_PAGE))
    value = _tile_value(tile["targets"][0]["expr"], *numbers)
    shown = tile["fieldConfig"]["defaults"]["mappings"][0]["options"][str(value)]
    assert (shown["text"], shown["color"]) == (text, color)


def test_no_two_rules_share_their_name_and_labels():
    """promtool's duplicate-rules lint: rules under one alert name differ by a label."""
    pairs = [(r["alert"], tuple(sorted(r["labels"].items())))
             for g in _operator_rules()["groups"] for r in g["rules"]]
    assert sorted(pairs) == sorted(set(pairs))


# --- the NATS dashboard -----------------------------------------------------------------------

# What the pinned exporter (0.20.3) writes with -varz and -jsz=streams, the only flags the chart gives
# it. gnatsd_varz_*: collector/collector.go builds one gauge per number (and per time of a known key)
# of the server's /varz, whose fields are Varz in nats-server's server/monitor.go (v2.15.3).
# jetstream_*: the descriptions in collector/jsz.go, those it sends for ?streams=true (no
# jetstream_consumer_*, and no jetstream_stream_limit_*, which needs config=true).
# process_*: exporter/exporter.go registers client_golang's process collector.
EXPORTED = {
    **{f"gnatsd_varz_{f}": "/varz" for f in (
        "start", "connections", "total_connections", "subscriptions", "slow_consumers",
        "in_msgs", "out_msgs", "in_bytes", "out_bytes", "mem", "cpu")},
    **{f"jetstream_server_{f}": "jsz.go" for f in ("total_streams", "total_consumers", "max_storage")},
    **{f"jetstream_account_{f}": "jsz.go" for f in ("storage_used", "memory_used")},
    **{f"jetstream_stream_{f}": "jsz.go" for f in ("total_bytes", "total_messages", "consumer_count")},
    "process_start_time_seconds": "exporter.go",
}
EXPORTER_ON = ("--set", "nats.exporter.enabled=true",
               "--set-json", 'networkPolicy.nats.metricsFrom=[{"podSelector":{}}]')


def _nats_dashboards(*extra: str) -> list[dict]:
    return [json.loads(d["data"]["nats.json"]) for d in render(*extra)
            if d["kind"] == "ConfigMap" and "nats.json" in d.get("data", {})]


def _metrics_of(expr: str) -> set[str]:
    """The metric names an expression reads: what is left without strings, label lists, ranges,
    functions and the operators' words."""
    bare = re.sub(r'"[^"]*"|\{[^}]*\}|\[[^\]]*\]|\b(?:by|on)\s*\([^)]*\)', " ", expr)
    return set(re.findall(r"\b[a-z_][a-z0-9_]*\b(?!\s*\()", bare)) - {"and", "or", "bool"}


def test_every_tile_of_the_nats_dashboard_reads_only_what_the_exporter_writes():
    (dash,) = _nats_dashboards(*EXPORTER_ON, *DASHBOARD)
    tiles = [p for p in dash["panels"] if p["type"] != "row"]
    read = [_metrics_of(t["expr"]) for p in tiles for t in p["targets"]]
    assert all(read) and set().union(*read) <= set(EXPORTED), set().union(*read) - set(EXPORTED)
    assert [p["title"] for p in tiles] == [
        "NATS", "Server uptime", "Exporter uptime", "Connections", "Subscriptions", "Slow consumers",
        "Messages per second", "Bytes per second", "Connections", "New connections per 5 min", "Subscriptions",
        "Streams", "Stored bytes per stream", "Messages per stream", "Consumers",
        "Consumers per stream", "JetStream storage used", "Server memory", "Server CPU"]


def test_the_nats_dashboard_has_no_texts_and_the_same_selectable_data_source():
    (dash,) = _nats_dashboards(*EXPORTER_ON, *DASHBOARD)
    assert not [p for p in dash["panels"] if "description" in p or p["type"] == "text"]
    assert dash["templating"] == _dashboard(*EXPORTER_ON)["templating"]
    assert {p["datasource"]["uid"] for p in dash["panels"] if p["type"] != "row"} == {"${datasource}"}
    assert dash["uid"] != _dashboard(*EXPORTER_ON)["uid"]


@pytest.mark.parametrize("extra", [
    (*DASHBOARD, "--set", "auth.metrics.enabled=true",
     "--set-json", 'networkPolicy.auth.metricsFrom=[{"podSelector":{}}]'),  # no exporter
    EXPORTER_ON,  # no dashboard switch
    (),
])
def test_no_nats_dashboard_without_exporter_and_dashboard_switch(extra):
    assert not _nats_dashboards(*extra)


def test_without_the_bundled_nats_there_is_no_nats_dashboard():
    # the exporter is refused there (above), so only the main dashboard can be on
    assert not _nats_dashboards(*DASHBOARD, "--set", "nats.bundled=false", "--set", "auth.natsUrl=tls://n:4222",
                                "--set", "bridge.natsUrl=tls://n:4222", "--set", "auth.metrics.enabled=true",
                                "--set-json", 'networkPolicy.auth.metricsFrom=[{"podSelector":{}}]')


# --- further labels on the dashboard ConfigMaps ------------------------------------------------


def _dashboard_labels(*extra: str) -> list[dict]:
    docs = render(*EXPORTER_ON, *DASHBOARD, *extra)
    return [d["metadata"]["labels"] for d in docs
            if d["kind"] == "ConfigMap" and "grafana_dashboard" in d["metadata"]["labels"]]


def test_dashboard_labels_go_on_both_config_maps_as_strings():
    plain = _dashboard_labels()
    more = _dashboard_labels("--set", "monitoring.dashboard.labels.example\\.org/team=ops",
                             "--set", "monitoring.dashboard.labels.shown=true",
                             "--set", "monitoring.dashboard.labels.tier=2")
    assert len(plain) == 2
    assert more == [{**p, "example.org/team": "ops", "shown": "true", "tier": "2"} for p in plain]


@pytest.mark.parametrize("label", ["grafana_dashboard", "app.kubernetes.io/name", "app.kubernetes.io/instance",
                                   "app.kubernetes.io/version", "app.kubernetes.io/managed-by", "helm.sh/chart"])
def test_dashboard_labels_refuse_the_charts_own(label: str, tmp_path: Path):
    p = tmp_path / "labels.yaml"
    p.write_text(yaml.safe_dump({"monitoring": {"dashboard": {"labels": {label: "x"}}}}))
    says = f"monitoring.dashboard.labels: {label} is set by the chart"
    assert says in fails(*EXPORTER_ON, *DASHBOARD, "-f", str(p))
