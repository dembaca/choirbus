import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
  createKey: vi.fn(),
}))
import { loads, unb64u, OWNER_KEY_LIFE, type Json } from "../trust/signedobj"
import { mockApi } from "../api/mock"
import { KeysRefused, type ConsoleApi, type KeysView } from "../api/types"
import { SEND_MS } from "../trust/limit"
import { RemoveKeyDialog, type RemoveKeyProps } from "./RemoveKeyDialog"
import { envelopeFor, isMovable, keysFailure, KeyStatus, LOGIN_REFUSED, YourKeys } from "./YourKeys"
import { forget, render } from "./hookTestHelper"
import type { Note } from "./useApprovals"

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
    const fresh = vi.fn((): Promise<Note | null> | null => Promise.resolve({ text: "Sign-in closed.", login: null }))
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

  it("Remove with a stale login opens the pop-up first, in the click, and asks only after it (#1594, #1768)", async () => {
    const order: string[] = []
    let resolve: (n: Note | null) => void = () => {}
    const fresh = vi.fn((): Promise<Note | null> | null => { order.push("pop-up"); return new Promise((r) => { resolve = r }) })
    const api = { ...mockApi(), keysRemove: vi.fn(async () => ({ keys: [], rp_id: "", origin: "" }) as never) }
    forget()
    const page = () => render(() => YourKeys({ api, anchor: "ann", fresh }))
    // the badges' element: its onRemove is what a key's × calls
    const badges = (function find(n: ReactNode): ReactElement<{ onRemove?: (k: typeof LISTED) => void }> | null {
      if (Array.isArray(n)) return n.map(find).find((x) => x) ?? null
      if (!isValidElement(n)) return null
      const el = n as ReactElement<{ onRemove?: (k: typeof LISTED) => void; children?: ReactNode }>
      return el.props.onRemove ? el : find(el.props.children)
    })(page())
    const dialog = () => (function find(n: ReactNode): ReactElement<RemoveKeyProps> | null {
      if (Array.isArray(n)) return n.map(find).find((x) => x) ?? null
      if (!isValidElement(n)) return null
      return n.type === RemoveKeyDialog ? n as ReactElement<RemoveKeyProps> : find((n as ReactElement<{ children?: ReactNode }>).props.children)
    })(page())
    badges?.props.onRemove?.(LISTED)
    expect(order).toEqual(["pop-up"]) // no question before the pop-up: it opens straight in the click
    expect(dialog()).toBeNull()
    resolve(null)
    await vi.waitFor(() => { expect(dialog()?.props.k).toBe(LISTED) })
    expect(api.keysRemove).not.toHaveBeenCalled() // the dialog's answer does that
    dialog()?.props.onAdd() // "Add a passkey first": the dialog goes, the way to add one opens
    expect(dialog()).toBeNull()
    expect(renderToStaticMarkup(page())).toContain('aria-label="Device name"')
  })

  /** The page with one listed key, and what its badge and its dialog get. */
  const opened = async (over: Partial<ConsoleApi>, fresh: (force: boolean) => Promise<Note | null> | null) => {
    forget()
    const keysList = vi.fn(async () => ({ rp_id: "", origin: "", keys: [LISTED], removed: [] }))
    const api = { ...mockApi(), keysList, ...over }
    const all = (n: ReactNode): ReactElement<Record<string, unknown>>[] => Array.isArray(n) ? n.flatMap(all)
      : isValidElement(n) ? [n as ReactElement<Record<string, unknown>>, ...all((n as ReactElement<{ children?: ReactNode }>).props.children)] : []
    const page = () => all(render(() => YourKeys({ api, anchor: "ann", fresh })))
    const badges = () => page().find((e) => e.props.onRemove)?.props as { onRemove: (k: typeof LISTED, b?: HTMLElement) => void }
    const dialog = () => page().find((e) => e.type === RemoveKeyDialog)?.props as unknown as RemoveKeyProps | undefined
    const list = () => page().find((e) => e.type === "ul") as unknown as { ref: { current: unknown } }
    await vi.waitFor(() => { expect((page().find((e) => e.props.onRemove)?.props.keys as unknown[]).length).toBe(1) })
    return { keysList, badges, dialog, list }
  }

  it("a removal the login service refused as too old gets a fresh login at the next click (#1768)", async () => {
    const forced: boolean[] = []
    const { badges, dialog } = await opened({ keysRemove: async () => { throw new KeysRefused(403, "x", "") } }, (force) => { forced.push(force); return null })
    badges().onRemove(LISTED)
    expect(await dialog()?.remove(LISTED)).toBe(false)
    expect(dialog()?.note?.text).toBe(LOGIN_REFUSED)
    dialog()?.gate(() => {})
    expect(forced).toEqual([false, true])
  })

  it.each([["gone", true], ["there", false], ["not read", false]])("a removal without an answer is never called done or not done, and the list read anew decides: the key is %s (#1768)", async (how, gone) => {
    const answers: { keysList?: () => Promise<KeysView> } = {}
    const listed = { rp_id: "", origin: "", keys: [LISTED], removed: [] }
    const keysList = vi.fn(() => answers.keysList?.() ?? Promise.resolve(listed))
    const { badges, dialog } = await opened({ keysRemove: () => new Promise(() => {}), keysList }, () => null)
    badges().onRemove(LISTED)
    answers.keysList = async () => { if (how === "not read") throw new Error("down"); return { ...listed, keys: gone ? [] : [LISTED] } }
    const remove = dialog()?.remove, before = keysList.mock.calls.length
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const went = remove?.(LISTED)
      await vi.advanceTimersByTimeAsync(SEND_MS)
      expect(await went).toBe(gone)
    } finally { vi.useRealTimers() }
    expect(keysList.mock.calls.length).toBe(before + 1)
    if (!gone) expect(dialog()?.note?.text).toBe("No answer: the passkey may have been removed.")
  })

  it.each([
    ["was closed", () => Promise.resolve({ text: "Sign-in closed.", login: null })],
    ["failed", () => Promise.reject(new Error("down"))],
  ])("tells the dialog that no fresh login came: the pop-up %s (#1768)", async (_how, ends) => {
    let next: () => Promise<Note | null> | null = () => null
    const { badges, dialog } = await opened({}, () => next())
    badges().onRemove(LISTED)
    next = ends
    const then = vi.fn(), not = vi.fn()
    dialog()?.gate(then, false, not)
    await vi.waitFor(() => { expect(not).toHaveBeenCalledTimes(1) })
    expect(then).not.toHaveBeenCalled()
  })

  it("focus goes back to the Remove button, or to the keys where it went with its key (#1768)", async () => {
    const { badges, dialog, list, keysList } = await opened({}, () => null)
    const button = { isConnected: true, focus: vi.fn() }, keys = { focus: vi.fn() }
    list().ref.current = keys
    for (const there of [true, false]) {
      button.isConnected = there
      badges().onRemove(LISTED, button as unknown as HTMLElement)
      dialog()?.onClose()
      expect(dialog()).toBeUndefined()
      expect([button.focus.mock.calls.length, keys.focus.mock.calls.length]).toEqual([1, there ? 0 : 1])
    }
    badges().onRemove(LISTED, button as unknown as HTMLElement)
    dialog()?.onAdd() // the device name takes the focus
    expect(dialog()).toBeUndefined()
    expect(keys.focus).toHaveBeenCalledTimes(1)
    badges().onRemove(LISTED)
    const reload = dialog()?.reload, before = keysList.mock.calls.length
    await reload?.()
    expect(keysList.mock.calls.length).toBe(before + 1)
  })

  it("a blocked pop-up's line offers the plain fresh login (#1594)", () => {
    const html = renderToStaticMarkup(<KeyStatus state={{ text: "Sign-in pop-up blocked.", login: "/login?fresh=1" }} />)
    expect(html).toContain("Sign-in pop-up blocked.")
    expect(html).toContain('<a href="/login?fresh=1">Sign in again</a>')
    expect(renderToStaticMarkup(<KeyStatus state={{ text: "Key removed.", login: null }} />)).not.toContain("<a")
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
