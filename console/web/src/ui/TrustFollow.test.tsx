import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { listing } from "./hookTestHelper"
import { sourceText } from "../sourceText"
import { TrustRefused } from "../api/types"
import { NO_RIGHT_TIP } from "./ApprovalsHome"
import { loads, parse, unb64u } from "../trust/signedobj"
import type { Operator } from "../api/types"
import {
  conditionsSet,
  FOLLOW_DEFAULT, followEnded, approvalsSignerOf, followSignerOf, LIST_UNREAD, NO_PASSKEY, readFollowSigner, followProblem, followLook, hostsOf, loadFollows, OtherHomes, repoOf, saveFollow, saveLabel, signFollow, type SavedFollow,
} from "./TrustFollow"

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))
import { sign } from "../trust/passkey"

const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [], build: { version: null, commit: null } } as unknown as Operator
const HOME = { name: "projekt-x", owner: "sub-alice", owner_anchor: "alice", state: "active" as const }
const NOW = 1_800_000_000

function storage(): Map<string, string> {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
    removeItem: (k: string) => { kept.delete(k) },
  })
  return kept
}

afterEach(() => { vi.unstubAllGlobals() })

describe("RT-6.54 the Manage page's follow of another person's crown", () => {
  it("starts off, with sandboxed only on and no other condition", () => {
    expect(FOLLOW_DEFAULT).toEqual({ on: false, whose: "owner", sandboxed: true, repo: "", hosts: "" })
  })

  it("says before a gesture why a choice cannot be signed", () => {
    const on = { ...FOLLOW_DEFAULT, on: true }
    expect(followProblem(on, "alice")).toBeNull()
    expect(followProblem({ ...on, whose: "any" }, undefined)).toBeNull()
    expect(followProblem({ ...on, whose: "any", sandboxed: false }, "alice")).toContain("Sandboxed only")
    expect(followProblem(on, undefined)).toContain("anchor is not known")
    expect(followProblem({ ...on, hosts: "h".repeat(129) }, "alice")).toContain("128 characters")
    // a pattern on the whole remote, no regular expression (the read of #1063): typed case and blanks are folded
    expect(followProblem({ ...on, repo: " GitHub.com/Acme/* " }, "alice")).toBeNull()
    expect(repoOf(" GitHub.com/Acme/* ")).toBe("github.com/acme/*")
    expect(followProblem({ ...on, repo: "github\\.com[:/]acme/" }, "alice")).toContain("repo pattern takes")
    expect(followProblem({ ...on, repo: "a".repeat(257) }, "alice")).toContain("longer than 256")
    expect(followProblem({ ...on, hosts: Array.from({ length: 17 }, (_, i) => `h${i}`).join(",") }, "alice")).toContain("At most 16")
    // the end of a follow has no condition to fail on
    expect(followProblem({ ...FOLLOW_DEFAULT, whose: "any", sandboxed: false, repo: "(" }, undefined)).toBeNull()
  })

  it("reads host names as typed: commas or blanks, lower case, each once", () => {
    expect(hostsOf(" Mac-Studio, nuc  mac-studio,")).toEqual(["mac-studio", "nuc"])
    expect(hostsOf("")).toEqual([])
  })

  it("says what this browser signed, and Off once it ran out or the home changed its owner", () => {
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 86400, owner: "alice" }
    expect(followLook(undefined, "alice", NOW)).toEqual({ value: "Off" })
    expect(followLook({ ...s, on: false }, "alice", NOW)).toEqual({ value: "Off" })
    expect(followLook(s, "alice", NOW)).toEqual({ value: "Coordinator", until: "2027-01-16" })
    expect(followLook(s, "alice", NOW + 86400)).toEqual({ value: "Off", why: "expired 2027-01-16" })
    expect(followLook(s, "bob", NOW)).toEqual({ value: "Off", why: "new owner" })
    expect(followLook({ ...s, whose: "any" }, "bob", NOW).value).toBe("Coordinator")
  })

  it("keeps what was signed per anchor and home, and reads nothing of another form", () => {
    const kept = storage()
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 1, owner: "alice" }
    saveFollow("ann", "projekt-x", s)
    saveFollow("ann", "other", { ...s, on: false })
    expect(loadFollows("ann")).toEqual({ "projekt-x": s, other: { ...s, on: false } })
    expect(loadFollows("bob")).toEqual({})
    kept.set("cb.trust.follow.ann", JSON.stringify({ a: { on: "yes" }, b: s }))
    expect(loadFollows("ann")).toEqual({ b: s })
    kept.set("cb.trust.follow.ann", "[")
    expect(loadFollows("ann")).toEqual({})
  })

  it("lists the homes of other people with what was signed here, and says where a follow counts", () => {
    storage()
    saveFollow("ann", "projekt-x", { ...FOLLOW_DEFAULT, on: true, until: Math.floor(Date.now() / 1000) + 86400, owner: "alice" })
    const html = renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-alice": "alice" }}
      member={[HOME, { name: "quiet", owner: "sub-bob", state: "halted" }]} />)
    for (const t of ["Homes of other people", "Owner alice", ">Coordinator<", ">until ", ">Off<", "Edit projekt-x"]) {
      expect(html).toContain(t)
    }
    expect(html).not.toContain("never an approval") // the note stands in the docs (RT-6.54), not on the page
    // without a login's anchor the rows are the list only: nothing to sign with
    const plain = renderToStaticMarkup(<OtherHomes api={mockApi()} me={{ ...me, anchor: undefined }} names={{}} member={[HOME]} />)
    expect(plain).not.toContain("<button")
    expect(plain).not.toContain("Tasks from")
  })

  it("offers Add agent in each row of a home of another person, where the page can open it (RT-6.50 step 11)", () => {
    const rows = [HOME, { name: "paused", owner: "sub-bob", state: "halted" as const }]
    const html = renderToStaticMarkup(<OtherHomes api={mockApi()} me={{ ...me, anchor: undefined }} names={{}} member={rows} onAddAgent={() => {}} />)
    for (const h of ["projekt-x", "paused"]) expect(html).toContain(`aria-label="Add agent to ${h}"`)
    expect(renderToStaticMarkup(<OtherHomes member={rows} names={{}} />)).not.toContain("Add agent")
  })

  it("says in an open home of another person that no agent of hers runs there, above the first field (#1812)", () => {
    storage()
    const rows = [HOME, { name: "paused", owner: "sub-bob", state: "halted" as const }]
    // the page says where it knows that none runs (`agentIn`): never from the list alone, which may be old
    const page = (noAgent: ((home: string) => boolean) | undefined, open = HOME.name) =>
      renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-alice": "alice" }} member={rows}
        agents={[]} open={open} noAgent={noAgent} onAddAgent={() => {}} />)
    const none = page(() => true)
    expect(none).toContain("No agent of yours here")
    // below the heading, above the first field, with the one "Add agent" of the open row inside it
    expect(none.indexOf("Coordination Settings")).toBeLessThan(none.indexOf("No agent of yours here"))
    expect(none.indexOf("No agent of yours here")).toBeLessThan(none.indexOf('aria-label="Accept tasks from in projekt-x"'))
    expect(none.split('aria-label="Add agent to projekt-x"').length - 1).toBe(1)
    expect(none.indexOf('aria-label="No agent of yours in projekt-x"')).toBeLessThan(none.indexOf('aria-label="Add agent to projekt-x"'))
    expect(none).toContain('aria-label="Add agent to paused"')           // a closed row keeps its own
    // an agent of hers there, a list not read, an older login service: nothing is said
    for (const known of [() => false, undefined])
      expect(page(known)).not.toContain("No agent of yours here")
    expect(page(() => true, "paused")).not.toContain("No agent of yours here")   // a halted home says nothing
    expect(page(() => true, "")).not.toContain("No agent of yours here")         // nor a closed row
  })

  it("keeps a gated home's follow Save off and says why (#1812)", () => {
    storage()
    // an agent of hers there states it follows, so the form offers its Save
    const agents = [{ name: "agent-a", home: "projekt-x", last_login: 0, follows: true }]
    const page = (noRight?: (home: string) => boolean | undefined) => renderToStaticMarkup(
      <OtherHomes api={mockApi()} me={me} names={{ "sub-alice": "alice" }} member={[HOME]}
        agents={agents} open={HOME.name} noRight={noRight} />)
    expect(page()).toContain('aria-label="Stop with passkey for projekt-x"')
    expect(page()).not.toContain(NO_RIGHT_TIP)
    // the end of a follow is never kept off: only setting one is
    const end = /<button[^>]*aria-label="Stop with passkey for projekt-x"[^>]*>/.exec(page(() => true))?.[0] ?? ""
    expect(end).not.toBe("")
    expect(end).not.toContain("title=") // (static markup reads no key list, so the button is off for that alone)
    expect(page(() => true)).not.toContain(NO_RIGHT_TIP.replace(/'/g, "&#x27;"))
    saveFollow("ann", "projekt-x", { ...FOLLOW_DEFAULT, on: true, until: NOW * 10, owner: "alice" })
    const set = /<button[^>]*aria-label="[^"]* for projekt-x"[^>]*>/.exec(page(() => true))?.[0] ?? ""
    expect(set).toContain('disabled=""')
    expect(set).toContain(NO_RIGHT_TIP.replace(/'/g, "&#x27;"))
  })

  /** What `signFollow` sent: the home and the record inside the envelope. */
  const sent = (api: { trustSend: ReturnType<typeof vi.fn> }, n = 0) => {
    const body = api.trustSend.mock.calls[n][0] as { home: string; envelope: string }
    const env = loads(new TextEncoder().encode(body.envelope)) as { object: string }
    return { home: body.home, obj: parse(unb64u(env.object))[1] as Record<string, unknown> }
  }

  it("saving names the owner's anchor exactly as the login service gave it, dotted, and folds repo and hosts", async () => {
    storage()
    const api = { ...mockApi(), ...listing("b2xk"), trustSend: vi.fn(async () => {}) }
    const home = { ...HOME, owner_anchor: "a.dembach" }   // a dot stays a dot: the hosts compare it as it is
    const choice = { on: true, whose: "owner" as const, sandboxed: true, repo: " GitHub.com/Acme/* ", hosts: "Mac-Studio, nuc mac-studio" }
    const s = await signFollow({ api, anchor: "ann", signerKey: "b2xk", home, choice, now: NOW, rp: "console.example" })
    const { home: to, obj } = sent(api)
    expect(to).toBe("projekt-x")
    expect(obj).toMatchObject({ kind: "follow", signer: "ann", signer_key: "b2xk", home: "projekt-x", persons: ["a.dembach"],
      owner: "named", sandboxed: "yes", repo: "github.com/acme/*", hosts: ["mac-studio", "nuc"], iat: NOW, until: NOW + 90 * 86400 })
    expect(s).toMatchObject({ on: true, owner: "a.dembach", until: NOW + 90 * 86400 })
    expect(loadFollows("ann")["projekt-x"]).toEqual(s)

    await signFollow({ api, anchor: "ann", signerKey: "b2xk", home, choice: { ...choice, whose: "any" }, now: NOW, rp: "console.example" })
    expect(sent(api, 1).obj).toMatchObject({ persons: [], owner: "any", sandboxed: "yes" })
  })

  it("switched off, saving signs the record that names nobody and no condition, and the button says so", async () => {
    storage()
    const api = { ...mockApi(), ...listing("b2xk"), trustSend: vi.fn(async () => {}) }
    const choice = { on: false, whose: "any" as const, sandboxed: true, repo: "github.com/acme/*", hosts: "nuc" }
    await signFollow({ api, anchor: "ann", signerKey: "b2xk", home: HOME, choice, now: NOW, rp: "console.example" })
    expect(sent(api).obj).toMatchObject({ persons: [], owner: "named", sandboxed: "no", repo: "", hosts: [] })
    expect(loadFollows("ann")["projekt-x"].on).toBe(false)
    expect([saveLabel(choice), saveLabel({ ...choice, on: true })]).toEqual(["Stop with passkey", "Save with passkey"])
  })

  it("signs a follow with a passkey from the key list when this browser holds none (RT-6.55, as the Asks page)", async () => {
    storage()   // empty: no key made in this browser
    const listed = { ...mockApi(), trustSend: vi.fn(async () => {}),
      keysList: vi.fn(async () => ({ rp_id: "console.example", origin: "https://console.example", removed: [],
        keys: [{ credential_id: "bGlzdGVk", alg: "ES256" as const, public_key: "AA", label: "laptop", added: 0 }] })) }
    const signer = await readFollowSigner(listed, "ann", "page.example")
    expect(signer).toEqual({ key: "bGlzdGVk", rp: "console.example", why: null })
    vi.mocked(sign).mockClear()
    await signFollow({ api: listed, anchor: "ann", signerKey: signer.key ?? "", home: HOME, choice: { ...FOLLOW_DEFAULT, on: true }, now: NOW, rp: signer.rp })
    expect(sent(listed).obj).toMatchObject({ signer: "ann", signer_key: "bGlzdGVk" })
    expect(vi.mocked(sign).mock.calls[0].slice(0, 2)).toEqual(["console.example", "bGlzdGVk"])
  })

  it("prefers this browser's own passkey while it is listed, and says why nothing can sign without one", async () => {
    const two = { rp_id: "console.example", keys: [{ credential_id: "Zmlyc3Q" }, { credential_id: "aGVyZQ" }] } as never
    expect(followSignerOf(two, "aGVyZQ", "page.example").key).toBe("aGVyZQ")
    expect(followSignerOf(two, "Z29uZQ", "page.example").key).toBe("Zmlyc3Q")   // a key no longer listed never signs
    expect(followSignerOf({ rp_id: "", keys: [] }, null, "page.example")).toEqual({ key: null, rp: "page.example", why: NO_PASSKEY })
    expect(NO_PASSKEY).toContain("Your Passkeys")
    // the list unread: this browser's key stands in, else the page says why
    expect(followSignerOf(null, "aGVyZQ", "page.example")).toEqual({ key: "aGVyZQ", rp: "page.example", why: null })
    expect(followSignerOf(null, null, "page.example").why).toBe(LIST_UNREAD)
    storage()
    const down = { ...mockApi(), keysList: vi.fn(async () => { throw new Error("down") }) }
    expect((await readFollowSigner(down, "ann", "page.example")).why).toBe(LIST_UNREAD)
  })

  it("an approvals setting prefers a key that counts for approvals, and takes any where none is known to (#1768)", () => {
    const key = (id: string, by?: string) => ({ credential_id: id, added: 1, ...(by ? { key_added: by } : {}) })
    const view = { rp_id: "console.example", keys: [key("Zmlyc3Q"), key("aGVyZQ"), key("aW4", "x")], removed: [] as object[] }
    const by = (stored: string | null) => approvalsSignerOf(view as never, stored, "page.example").key
    expect([by("aGVyZQ"), by("aW4"), by(null)]).toEqual(["Zmlyc3Q", "Zmlyc3Q", "Zmlyc3Q"]) // "aW4" may count: its signer cannot be read
    view.keys.shift()
    view.removed = [{ credential_id: "b2xk", at: 1 }] // begun anew: the one that was signed in goes before the one that was not
    expect(by("aGVyZQ")).toBe("aW4")
    view.keys.pop()
    expect(by("aGVyZQ")).toBe("aGVyZQ")
    expect(approvalsSignerOf(null, "aGVyZQ", "page.example")).toEqual({ key: "aGVyZQ", rp: "page.example", why: null })
  })

  it("keeps nothing when the gesture is cancelled or the send is refused", async () => {
    storage()
    const choice = { ...FOLLOW_DEFAULT, on: true }
    const args = { anchor: "ann", signerKey: "b2xk", home: HOME, choice, now: NOW, rp: "console.example" }
    const refused = { ...mockApi(), ...listing("b2xk"), trustSend: vi.fn(async () => { throw new TrustRefused("login_stale", 403) }) }
    await expect(signFollow({ ...args, api: refused })).rejects.toThrow(TrustRefused)
    expect(loadFollows("ann")).toEqual({})
    const api = { ...mockApi(), ...listing("b2xk"), trustSend: vi.fn(async () => {}) }
    vi.mocked(sign).mockRejectedValueOnce(new DOMException("cancelled", "NotAllowedError"))
    await expect(signFollow({ ...args, api })).rejects.toThrow()
    expect(api.trustSend).not.toHaveBeenCalled()
    expect(loadFollows("ann")).toEqual({})
    // a record the schema refuses never reaches the passkey either
    vi.mocked(sign).mockClear()
    await expect(signFollow({ ...args, api, choice: { ...choice, whose: "any", sandboxed: false } })).rejects.toThrow()
    expect(sign).not.toHaveBeenCalled()
  })

  it("reads what was signed again when the login's anchor arrives after the first paint", () => {
    storage()
    saveFollow("ann", "projekt-x", { ...FOLLOW_DEFAULT, on: true, until: Math.floor(Date.now() / 1000) + 86400, owner: "alice" })
    const page = (who: typeof me) => renderToStaticMarkup(<OtherHomes api={mockApi()} me={who} names={{}} member={[HOME]} />)
    expect(page({ ...me, anchor: undefined })).not.toContain(">Coordinator<")
    expect(page(me)).toContain(">Coordinator<")
    // the state is kept under the anchor as a key, so a later anchor mounts the rows anew
    expect(sourceText("ui/TrustFollow.tsx")).toMatch(/<OtherHomesOf key=\{me\?\.anchor \?\? ""\}/)
  })

  it("says so when the home got another owner than the one followed, until she follows the new one or leaves it", () => {
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 86400, owner: "alice" }
    expect(followEnded(s, "bob", NOW)).toBe(true)
    expect(followEnded(s, "alice", NOW)).toBe(false)
    expect(followEnded(s, undefined, NOW)).toBe(false)             // an owner without an anchor says nothing
    expect(followEnded({ ...s, on: false }, "bob", NOW)).toBe(false)
    expect(followEnded({ ...s, whose: "any" }, "bob", NOW)).toBe(false)   // follows the home, not the person
    expect(followEnded(s, "bob", NOW + 86400)).toBe(false)          // run out: nothing ended by the owner
    expect(followEnded({ ...s, left: "bob" }, "bob", NOW)).toBe(false)
    expect(followEnded({ ...s, left: "bob" }, "carol", NOW)).toBe(true)  // the next owner is a new notice
    expect(followEnded(undefined, "bob", NOW)).toBe(false)

    storage()
    saveFollow("ann", "projekt-x", { ...s, until: Math.floor(Date.now() / 1000) + 86400 })
    const moved = { ...HOME, owner: "sub-bob", owner_anchor: "bob" }
    const html = renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-bob": "bob" }} member={[moved]} />)
    for (const t of ["has a new owner. Your agents no longer accept its coordinator&#x27;s tasks.", "Accept from bob", "Leave it", ">new owner<"]) {
      expect(html).toContain(t)
    }
    saveFollow("ann", "projekt-x", { ...s, until: Math.floor(Date.now() / 1000) + 86400, left: "bob" })
    const left = renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-bob": "bob" }} member={[moved]} />)
    expect(left).not.toContain("Accept from bob")
    expect(left).toContain(">new owner<")   // the row still says why it is off
  })
})

describe("the follow's folded conditions (#1496)", () => {
  it("stand open as soon as one differs from a new follow's", () => {
    expect(conditionsSet({ ...FOLLOW_DEFAULT, on: true })).toBe(false)
    for (const patch of [{ whose: "any" as const }, { sandboxed: false }, { repo: "github.com/acme/*" }, { hosts: "lt4" }]) {
      expect(conditionsSet({ ...FOLLOW_DEFAULT, on: true, ...patch })).toBe(true)
    }
  })
})
