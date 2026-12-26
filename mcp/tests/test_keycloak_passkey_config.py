"""A Keycloak passkey (sign-in) in the bus client's browser flow (#1616, RT-6.34, ADR-040 point 5), read
from the files, with no container: the test realm and `dev/compose/seed.sh` say what the container
cases of `test_login_keycloak.py` prove against a running Keycloak.

The passkey is a realm setting (WebAuthn Passwordless Policy, "Enable Passkeys"), not a step of the
client's flow: our test realm's flow `agent-bus browser` is one password form with no cookie step (an
operator's copy of the realm's flow also has the second-factor sub-flow, which this test does not read). WebAuthn takes
no IP address as a relying-party id, so the switch is off on the test realm's issuer (an IP address)
and `seed.sh` turns it on only where Keycloak has a host name (the quick start profile). A real passkey
is not proven here or in CI; the lab tries one before the release.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REALM = json.loads((ROOT / "mcp" / "tests" / "keycloak" / "realm.json").read_text())
SEED = (ROOT / "dev" / "compose" / "seed.sh").read_text()
COMPOSE = (ROOT / "dev" / "compose" / "compose.yml").read_text()
QUICKSTART = (ROOT / "dev" / "compose" / "compose.quickstart.yml").read_text()


def _seed_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}\n", SEED, re.S | re.M)
    assert match, f"seed.sh has no function {name}"
    return match.group(1)


def test_the_realm_requires_user_verification_for_a_passkey():
    assert REALM["webAuthnPolicyPasswordlessUserVerificationRequirement"] == "required"


def test_the_test_realm_leaves_passkeys_off_on_its_ip_issuer():
    assert REALM["webAuthnPolicyPasswordlessPasskeysEnabled"] is False
    assert re.search(r'KC_HOSTNAME: "http://127\.0\.0\.1:', COMPOSE)


def test_the_test_realms_client_flow_is_one_password_form_without_a_cookie_step():
    (flow,) = [f for f in REALM["authenticationFlows"] if f["alias"] == "agent-bus browser"]
    executions = flow["authenticationExecutions"]
    assert [(e["authenticator"], e["requirement"]) for e in executions] == [
        ("auth-username-password-form", "REQUIRED")]
    (client,) = [c for c in REALM["clients"] if c["clientId"] == "agent-bus"]
    assert client["authenticationFlowBindingOverrides"]["browser"] == flow["id"]


def test_seed_sets_the_policy_and_the_required_action_on_every_run():
    body = _seed_function("seed_passkeys")
    assert "webAuthnPolicyPasswordlessUserVerificationRequirement=required" in body
    assert "authentication/required-actions/webauthn-register-passwordless" in body
    assert "enabled=true" in body
    assert re.search(r"^\s+seed_passkeys$", SEED, re.M)


def test_seed_turns_passkeys_on_only_for_the_profile_with_a_host_name():
    body = _seed_function("seed_passkeys")
    assert "local on=false" in body
    assert re.search(r"if quickstart; then on=true; fi", body)
    assert "webAuthnPolicyPasswordlessPasskeysEnabled=$on" in body
    assert re.search(r'KC_HOSTNAME: "https://localhost:', QUICKSTART)
