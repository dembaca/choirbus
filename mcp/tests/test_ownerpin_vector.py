"""RT-6.55 step 8: the owner's fixed pin line, held to the vector "Your Passkeys" on the console's page "Manage" is held
to as well (tests/vectors/pin-line.json, console/web/src/trust/pinline.test.ts): the same key list gives
the same line in Python and TypeScript."""
from __future__ import annotations

import json
from pathlib import Path

from choirbus import ownerpin, signedobj

VECTOR = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "pin-line.json").read_text())


def test_the_line_is_the_encoders_from_the_key_list() -> None:
    view = VECTOR["view"]
    keys = tuple((k["alg"], ownerpin.shortest(signedobj.unb64u(k["public_key"]), k["alg"])) for k in view["keys"])
    assert all(pk is not None for _a, pk in keys)
    pin = ownerpin.OwnerPin(VECTOR["anchor"], view["rp_id"], view["origin"], keys)  # type: ignore[arg-type]
    assert ownerpin.encode(pin) == VECTOR["line"]
    assert ownerpin.parse(VECTOR["line"]) == pin


def test_a_key_without_a_pin_form_has_none() -> None:
    u = VECTOR["unpinnable"]
    assert ownerpin.shortest(signedobj.unb64u(u["public_key"]), u["alg"]) is None
