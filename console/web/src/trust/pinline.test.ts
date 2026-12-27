import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import type { KeysView } from "../api/types"
import { pinLine, shortest } from "./pinline"
import { unb64u } from "./signedobj"

// the vector ownerpin.encode made (mcp/tests/test_ownerpin_vector.py checks it the same way)
const vector = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/pin-line.json", import.meta.url)), "utf8")) as {
  anchor: string; view: KeysView; line: string; unpinnable: { alg: string; public_key: string } }

describe("RT-6.55 step 8 the owner's fixed pin line under \"Your Passkeys\" on the page \"Manage\"", () => {
  it("makes the line the host's ownerpin.encode makes from the same key list (ES256, EdDSA, RS256)", async () => {
    expect(await pinLine(vector.anchor, vector.view)).toBe(vector.line)
  })

  it("no line without a key, an anchor or a relying party, or for a key without a pin form", async () => {
    const view = vector.view
    expect(await pinLine("", view)).toBeNull()
    expect(await pinLine("dion", { ...view, keys: [] })).toBeNull()
    expect(await pinLine("dion", { ...view, rp_id: "" })).toBeNull()
    expect(await shortest(vector.unpinnable.alg, unb64u(vector.unpinnable.public_key))).toBeNull()
    expect(await shortest("ES256", unb64u(view.keys[1]?.public_key ?? ""))).toBeNull()   // an Ed25519 key as ES256
  })
})
