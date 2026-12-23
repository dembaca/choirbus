import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type HomesAnswer, type Operator } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { chatApprovalLevel, loads, parse, unb64u } from "../trust/signedobj"
import { approvalHomes, signApprovals, targetsOf } from "./approvalsSign"
import { boxState, holding, OffDialog, OFF_QUESTION, OFF_WARNING, SignedApprovals } from "./SignedApprovals"

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))
import { sign } from "../trust/passkey"

const NOW = 1_800_000_000
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const data = { owned: [{ name: "shop", retired: false }, { name: "old", retired: true }],
  member: [{ name: "acme", state: "active" }], offered: [], names: {} } as unknown as HomesAnswer
const saved = (patch: Partial<SavedApprovals> = {}): SavedApprovals => ({ default: "most", homes: [], iat: NOW, until: NOW + 100, ...patch })

function storage(): void {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
  })
}
afterEach(() => { vi.unstubAllGlobals() })

const box = (now = NOW): string =>
  renderToStaticMarkup(<SignedApprovals api={mockApi()} me={me} data={data} now={now * 1000} />)

describe("RT-6.52 the Manage page's Signed Approvals box (#1379)", () => {
  it("shows All, every class signed and nothing to renew where this browser signed nothing", () => {
    storage()
    const html = box()
    expect(html).toContain("Signed Approvals")
    expect(html).toContain("Default setting")
    expect(html).toMatch(/aria-pressed="true">All</)
    expect(html.match(/data-signed="true"/g)).toHaveLength(3)
    expect(html).toContain("Your Passkeys")
    expect(html).not.toContain("Renew")
    expect(html).not.toContain(">Sign<")
  })

  it("shows what this browser signed, its end and Renew; after the end All holds again", () => {
    storage()
    saveApprovals("ann", saved())
    const html = box()
    expect(html).toMatch(/aria-pressed="true">All but routine</)
    expect(html.match(/data-signed="false"/g)).toHaveLength(1)
    expect(html).toContain("until ")
    expect(html).toContain(">Renew<")
    const late = box(NOW + 100)
    expect(late).toMatch(/aria-pressed="true">All</)
    expect(late).not.toContain("Renew")
  })

  it("keeps a change pending until signed, and asks only on the way to Off", () => {
    expect(boxState(saved(), "host", NOW)).toMatchObject({ base: "most", level: "host", pending: true, asks: false })
    expect(boxState(saved(), "none", NOW)).toMatchObject({ pending: true, asks: true })
    expect(boxState(saved({ default: "none" }), "none", NOW)).toMatchObject({ pending: false, asks: false })
    expect(boxState(saved(), "most", NOW).pending).toBe(false)
    // nothing known here: "All" can still be signed, to withdraw what another browser signed
    expect(boxState(null, "all", NOW)).toMatchObject({ base: "all", pending: true })
    expect(boxState(null, null, NOW).pending).toBe(false)
    expect(holding(saved(), NOW + 100)).toBeNull()
    const html = renderToStaticMarkup(<OffDialog onCancel={() => {}} onConfirm={() => {}} />)
    expect(OFF_QUESTION).toBe("Turn signing off?")
    expect(OFF_WARNING).toBe("Be aware that anyone with access to your Mattermost account can approve as you without a second authentication factor.")
    expect(html).toContain(OFF_QUESTION)
    expect(html).toContain(OFF_WARNING)
  })

  it("reads a stored setting only in the record's shape", () => {
    storage()
    for (const bad of ["x", "null", JSON.stringify({ ...saved(), default: "some" }), JSON.stringify({ ...saved(), homes: [{ home: "a" }] })]) {
      localStorage.setItem("cb.trust.approvals.ann", bad)
      expect(loadApprovals("ann")).toBeNull()
    }
  })

  const api = (refuse: Record<string, string> = {}) => ({ ...mockApi(), trustSend: vi.fn(async ({ home }: { home: string; envelope: string }) => {
    const state = refuse[home]
    if (state !== undefined) throw new TrustRefused(state, 403, state === "login_stale" ? "/login?fresh=1" : null)
  }) })
  const run = (a: ReturnType<typeof api>, patch: Partial<Parameters<typeof signApprovals>[0]> = {}) => signApprovals({
    api: a, anchor: "ann", signerKey: "a2V5", rp: "console.example", now: NOW, level: "host", homes: [], last: null,
    targets: { required: ["shop"], other: ["acme"] }, ...patch,
  })

  it("names every live home, the ones with an agent of the person's first", () => {
    expect(approvalHomes(data)).toEqual(["shop", "acme"])
    expect(targetsOf(["shop", "acme"], [{ home: "acme" }, { home: "gone" }] as never)).toEqual({ required: ["acme"], other: ["shop"] })
    expect(targetsOf(["shop"], null)).toEqual({ required: [], other: ["shop"] })
  })

  it("signs one record with one gesture for 30 days and sends it to every home", async () => {
    storage()
    vi.mocked(sign).mockClear()
    const a = api()
    const got = await run(a)
    expect(sign).toHaveBeenCalledTimes(1)
    expect(a.trustSend.mock.calls.map((c) => c[0].home)).toEqual(["shop", "acme"])
    expect(a.trustSend.mock.calls[0][0].envelope).toBe(a.trustSend.mock.calls[1][0].envelope)
    const env = loads(new TextEncoder().encode(a.trustSend.mock.calls[0][0].envelope)) as { object: string }
    const obj = parse(unb64u(env.object))[1] as Record<string, unknown>
    expect(obj).toMatchObject({ kind: "chat-approvals", signer: "ann", default: "host", homes: [], iat: NOW, until: NOW + 30 * 86400 })
    expect(chatApprovalLevel(obj as never, "shop")).toBe("host")
    expect(got.problem).toBeNull()
    expect(loadApprovals("ann")).toEqual(got.saved)
  })

  it("numbers a record after the one signed last, even with a clock that went back", async () => {
    storage()
    const got = await run(api(), { last: saved({ iat: NOW + 5 }) })
    expect(got.saved?.iat).toBe(NOW + 6)
  })

  it("passes over a home without an agent of the person's, and reports every other failure", async () => {
    storage()
    expect((await run(api({ acme: "refused" }))).problem).toBeNull()
    expect((await run(api({ shop: "refused" }))).problem).toContain("Not sent to shop.")
    expect((await run(api({ acme: "rate" }))).problem).toContain("Not sent to acme.")
    const stale = api({ shop: "login_stale" })
    expect(await run(stale)).toMatchObject({ saved: null, login: "/login?fresh=1" })
    expect(stale.trustSend).toHaveBeenCalledTimes(1)
  })

  it("keeps nothing where no home took the record or the gesture was cancelled", async () => {
    storage()
    expect((await run(api({ shop: "refused", acme: "refused" }))).saved).toBeNull()
    expect((await run(api({ acme: "refused" }), { targets: { required: [], other: ["acme"] } })).problem).toContain("no agent of yours")
    vi.mocked(sign).mockRejectedValueOnce(new DOMException("cancelled", "NotAllowedError"))
    await expect(run(api())).rejects.toThrow("cancelled")
    expect(loadApprovals("ann")).toBeNull()
  })
})
