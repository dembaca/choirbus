"""Which machine an agent runs on (#1623): machine.name_of's order and bounds.

The agent states the value itself, so no right, filter or decision ever follows
from it; the tests pin the order (a setting, Kubernetes with its namespace, a
cloud session, the short host name) and the bound (at most 80 printable
characters, else nothing).
"""

from choirbus import machine


def read_file_throwing(path: str) -> str:
    raise OSError(path)


def test_a_setting_names_the_machine():
    assert machine.name_of({"CB_AGENT_MACHINE": "demo-box"}) == "demo-box"
    # stripped, and the first of the order: nothing else is looked at
    assert machine.name_of({"CB_AGENT_MACHINE": " demo-box ", "KUBERNETES_SERVICE_HOST": "10.0.0.1"}) == "demo-box"
    assert machine.name_of({"CB_AGENT_MACHINE": ""}, hostname="host.example.org") == "host"


def test_kubernetes_names_the_cluster_and_the_namespace(tmp_path, monkeypatch):
    env = {"KUBERNETES_SERVICE_HOST": "10.96.0.1"}
    # the pod's service-account file first, never the node's name
    assert machine.name_of(env, hostname="node-3", read_namespace_file=lambda p: "choirbus\n") == "Kubernetes · choirbus"
    # and read for real without a reader: a pod states its namespace with no setting of its own
    mounted = tmp_path / "namespace"
    mounted.write_text("choirbus\n")
    monkeypatch.setattr(machine, "K8S_NAMESPACE_FILE", str(mounted))
    assert machine.name_of(env, hostname="node-3") == "Kubernetes · choirbus"
    monkeypatch.setattr(machine, "K8S_NAMESPACE_FILE", str(tmp_path / "absent"))
    assert machine.name_of(env, hostname="node-3") == "Kubernetes"  # not mounted: the cluster alone
    # a reader that fails stands in for a file that is not there; then the setting, else nothing
    assert machine.name_of(env, hostname="node-3", read_namespace_file=read_file_throwing) == "Kubernetes"
    assert machine.name_of({**env, "POD_NAMESPACE": "agents"}, hostname="node-3",
                           read_namespace_file=read_file_throwing) == "Kubernetes · agents"
    # both there: the mounted file wins over the setting
    assert machine.name_of({**env, "POD_NAMESPACE": "agents"}, hostname="node-3",
                           read_namespace_file=lambda p: "choirbus\n") == "Kubernetes · choirbus"


def test_a_cloud_session_names_the_cloud():
    assert machine.name_of({"CLAUDE_CODE_REMOTE": "true"}, hostname="worker-1") == "Cloud"
    assert machine.name_of({"CLAUDE_CODE_REMOTE": "True "}, hostname="worker-1") == "Cloud"
    # only a literal true, as hostjoin reads it
    assert machine.name_of({"CLAUDE_CODE_REMOTE": "false"}, hostname="worker-1") == "worker-1"


def test_the_short_host_name_and_no_container_id():
    assert machine.name_of({}, hostname="Mariusz-MacBook.local") == "Mariusz-MacBook"
    assert machine.name_of({}, hostname="host.example.org") == "host"
    # a container id states nothing: the view says unknown
    assert machine.name_of({}, hostname="a1b2c3d4e5f6") is None
    assert machine.name_of({}, hostname="0f1e2d3c4b5a6f7") is None


def test_an_ip_address_as_host_name_states_nothing():
    for host in ("10.0.0.5", "192.168.1.20", "::1", "fe80::1%en0", "2001:db8::7"):
        assert machine.name_of({}, hostname=host) is None, host
    assert machine.name_of({}, hostname="ip-10-0-0-5.example.org") == "ip-10-0-0-5"


def test_nothing_over_the_bound_or_not_printable():
    over = "x" * 81
    assert machine.name_of({"CB_AGENT_MACHINE": over}) is None
    assert machine.name_of({"CB_AGENT_MACHINE": "x" * 80}) == "x" * 80
    assert machine.name_of({"CB_AGENT_MACHINE": "a\tb"}) is None
    assert machine.name_of({"CB_AGENT_MACHINE": "a\u200eb"}) is None  # a direction mark: not printable
    # printable to str.isprintable, yet shown as nothing
    for invisible in ("\u3164", "\u115f", "\uffa0", "\u2800", "\u034f", "\ufe0f"):
        assert machine.name_of({"CB_AGENT_MACHINE": f"a{invisible}b"}) is None, repr(invisible)
        assert machine.name_of({}, hostname=invisible) is None, repr(invisible)
    # a namespace of Kubernetes' full 63 characters fits
    assert machine.name_of({"KUBERNETES_SERVICE_HOST": "x", "POD_NAMESPACE": "n" * 63},
                           read_namespace_file=read_file_throwing) == "Kubernetes · " + "n" * 63
    # up to three combining marks on a letter, no more
    assert machine.name_of({"CB_AGENT_MACHINE": "a" + "\u0301" * 3 + "b"}) is not None
    assert machine.name_of({"CB_AGENT_MACHINE": "a" + "\u0301" * 4}) is None
    assert machine.name_of({"CB_AGENT_MACHINE": "a" + "\u0301" * 30}) is None
    assert machine.name_of({"CB_AGENT_MACHINE": "a\u0301" * 4}) == "a\u0301" * 4  # each letter counts anew
    # spacing marks (Mc) stack over nothing: a Burmese name stands
    assert machine.name_of({"CB_AGENT_MACHINE": "မြို့"}) == "မြို့"
    # a hand-set namespace that cannot be shown leaves the cluster's name
    for bad in ("n" * 68, "a\u3164b"):
        assert machine.name_of({"KUBERNETES_SERVICE_HOST": "x", "POD_NAMESPACE": bad},
                               read_namespace_file=read_file_throwing) == "Kubernetes", bad
    # str.isprintable: control and direction characters are out, letters of any alphabet in
    assert machine.name_of({"CB_AGENT_MACHINE": "café"}) == "café"
    assert machine.name_of({"CB_AGENT_MACHINE": "Küche"}) == "Küche"
    # a blank value is unset: the next of the order states the machine
    assert machine.name_of({"CB_AGENT_MACHINE": "  "}, hostname="host.example.org") == "host"
