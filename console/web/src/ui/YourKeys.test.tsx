import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"

vi.mock("../trust/passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
  createKey: vi.fn(),
}))
import { loads, unb64u, OWNER_KEY_LIFE, type Json } from "../trust/signedobj"
import { mockApi } from "../api/mock"
import { KeysRefused } from "../api/types"
import { CONSOLE_ONLY_TEXT, envelopeFor, FRESH_TEXT, isMovable, keysFailure, YourKeys } from "./YourKeys"

const FRESH = { cred: "Zmw", pub: "cHVi", alg: "ES256" as const, label: "phone" }
const LISTED = { credential_id: "b2xk", alg: "ES256" as const, public_key: "cHVi", label: "laptop", added: 1 }
const parts = (b64: string) => {
  const env = loads(unb64u(b64)) as { object: string; proofs: Record<string, Json> } // the envelope as the route takes it: base64url of its canonical bytes
  return { obj: loads(unb64u(env.object)) as Record<string, Json>, proofs: Object.keys(env.proofs).sort() }
}

describe("RT-6.55 Your signing keys", () => {
  it("renders the page with only the way to add a first key, and says what a key changes", () => {
    const html = renderToStaticMarkup(<YourKeys api={mockApi()} anchor="ann" />)
    expect(html).toContain("Your signing keys")
    expect(html).toContain("Add your first key")
    // dembaca's text of 2026-12-21: no paragraph about who can read the list
    expect(html).not.toContain("Every agent of the bus can read the list")
    // a key on the list: a host takes only signed answers (RT-6.55)
    expect(CONSOLE_ONLY_TEXT).toContain("given here in the console are signed")
    expect(CONSOLE_ONLY_TEXT).toContain("no longer approves anything")
    expect(html).toContain("no longer approves anything")
    // without a key no pin line, no removed count, no lost-device note
    expect(html).not.toContain("CB_OWNER_PIN")
    expect(html).not.toContain("If you lose a device")
  })

  it("a login older than 10 minutes shows the fresh-login hint where the add button was", () => {
    const html = renderToStaticMarkup(<YourKeys api={mockApi()} anchor="ann" loginStale freshLogin="/login?fresh=1" />)
    expect(html).toContain(FRESH_TEXT)
    expect(html).toContain('href="/login?fresh=1"')
    expect(html).not.toContain("Add your first key")
    expect(html).not.toContain("Add key")
  })

  it("says what each refusal of the login service means for the person", () => {
    expect(keysFailure(new KeysRefused(503, "x", ""))).toContain("relying party")
    expect(keysFailure(new KeysRefused(403, "x", ""))).toContain("Sign in again")
    expect(keysFailure(new KeysRefused(400, "the keys of this service are made for a", "relying-party"))).toContain("address the operator set")
    expect(keysFailure(new KeysRefused(409, "this credential was removed and is never taken in again", "removed"))).toContain("never taken in again")
  })

  it("the stand-in api keeps a list the page can add to and remove from", async () => {
    const api = mockApi()
    expect((await api.keysList()).keys).toEqual([])
    const added = await api.keysPut("AAAA")
    expect(added.keys).toHaveLength(1)
    const after = await api.keysRemove(added.keys[0]?.credential_id ?? "")
    expect(after.keys).toEqual([])
    expect(after.removed).toHaveLength(1)
  })

  it("the first key is signed by itself for the operator's pair, a further one by a listed key", async () => {
    const view = { rp_id: "console.example", origin: "https://console.example", keys: [], removed: [] }
    const first = parts(await envelopeFor("ann", FRESH, undefined, view))
    expect(first.obj).toMatchObject({ kind: "first-key", anchor: "ann", rp: "console.example", origin: "https://console.example" })
    expect(first.proofs).toEqual(["new_key_assertion"])
    expect(Number(first.obj.exp) - Number(first.obj.iat)).toBe(OWNER_KEY_LIFE) // the login service's FirstKeyLife
    const more = parts(await envelopeFor("ann", FRESH, LISTED, { ...view, keys: [LISTED] }))
    expect(more.obj).toMatchObject({ kind: "key-added", signer: "ann", signer_key: "b2xk" })
    expect(more.proofs).toEqual(["assertion", "new_key_assertion"])
    expect(OWNER_KEY_LIFE).toBe(600)
  })

  it("offers the browser's earlier passkey only while it is not on the list", () => {
    const view = { rp_id: "", origin: "", keys: [LISTED], removed: [] }
    expect(isMovable({ cred: "b2xk" }, view)).toBe(false)
    expect(isMovable({ cred: "other" }, view)).toBe(true)
    expect(isMovable(null, view)).toBe(false)
    expect(isMovable({ cred: "other" }, null)).toBe(false)
  })
})
