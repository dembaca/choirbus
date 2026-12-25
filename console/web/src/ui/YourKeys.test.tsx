import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"

vi.mock("../trust/passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
  createKey: vi.fn(),
}))
import { loads, unb64u, OWNER_KEY_LIFE, type Json } from "../trust/signedobj"
import { mockApi } from "../api/mock"
import { KeysRefused } from "../api/types"
import { envelopeFor, isMovable, keysFailure, LOGIN_REFUSED, YourKeys } from "./YourKeys"

const FRESH = { cred: "Zmw", pub: "cHVi", alg: "ES256" as const, label: "phone" }
const LISTED = { credential_id: "b2xk", alg: "ES256" as const, public_key: "cHVi", label: "laptop", added: 1 }
const parts = (b64: string) => {
  const env = loads(unb64u(b64)) as { object: string; proofs: Record<string, Json> } // the envelope as the route takes it: base64url of its canonical bytes
  return { obj: loads(unb64u(env.object)) as Record<string, Json>, proofs: Object.keys(env.proofs).sort() }
}

describe("RT-6.55 Your Passkeys", () => {
  it("renders the page with only the way to add a passkey, and no explanatory line", () => {
    const html = renderToStaticMarkup(<YourKeys api={mockApi()} anchor="ann" />)
    expect(html).toContain("Your Passkeys")
    expect(html).toContain("Add passkey")
    expect(html).not.toContain("<p")
    expect(html).not.toContain("CB_OWNER_PIN") // without a key no pin line
  })

  it("a login older than 10 minutes keeps Add passkey and shows no notice (#1594)", () => {
    const html = renderToStaticMarkup(<YourKeys api={mockApi()} anchor="ann" fresh={() => Promise.resolve(null)} />)
    expect(html).toContain("Add passkey")
    expect(html).not.toContain("<p")
    expect(html).not.toContain("/login?fresh=1")
  })

  it("a stale login at Add passkey opens the fresh login first, and asks the device name only after it (#1594)", async () => {
    let tree: ReactNode = null
    const fresh = vi.fn((): Promise<string | null> | null => Promise.resolve("Sign-in closed."))
    function Grab() { tree = YourKeys({ api: mockApi(), anchor: "ann", fresh }); return tree }
    renderToStaticMarkup(<Grab />)
    // the add button's element: its gate is what the click goes through
    const add = (function find(n: ReactNode): ReactElement<{ gate?: (then: () => void) => void }> | null {
      if (Array.isArray(n)) return n.map(find).find((x) => x) ?? null
      if (!isValidElement(n)) return null
      const el = n as ReactElement<{ gate?: (then: () => void) => void; children?: ReactNode }>
      return el.props.gate ? el : find(el.props.children)
    })(tree)
    const asked = vi.fn()
    expect(fresh).not.toHaveBeenCalled()
    add?.props.gate?.(asked)
    expect(fresh).toHaveBeenCalledWith(false)
    await Promise.resolve()
    expect(asked).not.toHaveBeenCalled() // closed: no device name asked
    fresh.mockReturnValueOnce(null) // a fresh login: at once, nothing awaited before the passkey prompt
    add?.props.gate?.(asked)
    expect(asked).toHaveBeenCalledTimes(1)
  })

  it("says what each refusal of the login service means for the person", () => {
    expect(keysFailure(new KeysRefused(503, "x", ""))).toContain("relying party")
    expect(keysFailure(new KeysRefused(403, "x", ""))).toBe(LOGIN_REFUSED)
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
