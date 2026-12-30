// The page that the tests of the dialog before a passkey is removed start from (#1768, RT-6.55 step 5). The records are
// really signed (softPasskey) and judged by the hosts' rules (trust/ownSettings.ts, held to the hosts by the shared
// vectors). Each test file mocks "react" itself: a mock counts for the file it stands in.
import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, expect, vi } from "vitest"
import { mockApi } from "../api/mock"
import type { ConsoleApi, HomesAnswer, KeysView, MyAgent, PersonKey, TrustOwn } from "../api/types"
import { chatApprovalsEnvelope, followEnvelope, foreignRequestsEnvelope, keyAddedEnvelope, mandateEnvelope, patternEnvelope } from "../trust/build"
import { b64u, type Bytes } from "../trust/signedobj"
import { forget, leave, pageGlobals, render } from "./hookTestHelper"
import { grouped } from "./removal"
import { readRemoval } from "./removalSign"
import { RemoveKeyDialog, type RemoveKeyProps } from "./RemoveKeyDialog"

export const NOW = Math.floor(Date.now() / 1000), DAY = 86400
export const ORIGIN = "https://console.example"
/** The software authenticator, which only a test file may import (softPasskey.test.ts): each hands its own in. */
let soft: { credentials: { create(o: CredentialCreationOptions): Promise<unknown>; get(o: CredentialRequestOptions): Promise<unknown> } }
const data = {
  owned: [{ name: "meadow" }, { name: "garden" }, { name: "old", retired: { by: "s0", admin: false, at: 1 } }],
  member: [{ name: "shop", owner: "s-erin", owner_anchor: "erin", state: "active" }], offered: [], names: {},
} as unknown as HomesAnswer

/** What a test starts from and changes; `removalPage` sets it anew before each. */
export const given = {} as {
  phone: PersonKey; laptop: PersonKey; keys: KeysView; answer: TrustOwn | null | Error; api: ConsoleApi
  order: string[]; refuse: (home: string) => Error | null; prompts: number; dismiss: (n: number) => boolean
  props: RemoveKeyProps
}
export const gate = vi.fn((then: () => void, _force?: boolean, _not?: () => void) => { then() })

/** `by`: the key that signed it in. */
export async function newKey(label: string, by?: PersonKey): Promise<PersonKey> {
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
  const k: PersonKey = { credential_id: b64u(new Uint8Array(made.rawId)), alg: "ES256", public_key: b64u(new Uint8Array(made.response.getPublicKey())), label, added: 1 }
  return by ? signedIn(k, by) : k
}
export const signedIn = async (k: PersonKey, by: PersonKey): Promise<PersonKey> => ({ ...k, key_added: b64u(await keyAddedEnvelope({
  signer: "ann", signerKey: by.credential_id, key: { cred: k.credential_id, pub: k.public_key, alg: k.alg, label: k.label }, now: NOW, rp: "console.example" })) })
/** The laptop came first and signed the phone in: it counts for sure once the phone is gone. */
export const laptopFirst = async (...more: PersonKey[]): Promise<void> => {
  given.laptop = { ...given.laptop }
  delete given.laptop.key_added
  given.phone = await signedIn(given.phone, given.laptop)
  given.props.k = given.phone
  given.keys = { ...given.keys, keys: [given.laptop, given.phone, ...more] }
}

/** A person with two passkeys: the phone, which goes, came first and signed the laptop in. Called once a file. */
export function removalPage(passkey: typeof soft): void {
  soft = passkey
  beforeEach(async () => {
    forget()
    for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
    given.order = []; given.prompts = 0; given.refuse = () => null; given.dismiss = () => false
    vi.stubGlobal("PublicKeyCredential", class {})
    vi.stubGlobal("navigator", { credentials: soft.credentials })
    given.phone = await newKey("Phone"); given.laptop = await newKey("Laptop", given.phone)
    given.keys = { rp_id: "console.example", origin: ORIGIN, removed: [], keys: [given.phone, given.laptop] }
    given.answer = { state: "complete", records: [] }
    const mine = ["meadow", "garden", "shop"].map((home) => ({ name: `a-${home}`, home, last_login: 0 }) as MyAgent)
    given.api = {
      ...mockApi(), keysList: async () => given.keys, homes: async () => data, myAgents: async () => ({ agents: mine }),
      trustOwn: async () => { if (given.answer instanceof Error) throw given.answer; return given.answer },
      trustSend: async ({ home }) => { const no = given.refuse(home); if (no) throw no; given.order.push(`send ${home}`) },
    }
    given.props = {
      api: given.api, anchor: "ann", k: given.phone, gate, note: null, onClose: vi.fn(), onAdd: vi.fn(), reload: vi.fn(async () => {}),
      remove: vi.fn(async () => { given.order.push("remove"); return true }),
    }
    gate.mockReset().mockImplementation((then) => { then() })
  })
  afterEach(() => { leave(); forget(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
}

const by = (iat: number, k = given.phone) => ({ signer: "ann", signerKey: k.credential_id, rp: "console.example", now: iat })
export const approvals = (iat: number, over: object = {}, k = given.phone) => chatApprovalsEnvelope({
  ...by(iat, k), default: "most", homes: [{ home: "shop", level: "host" }], until: iat + 30 * DAY, ...over })
export const requests = (iat: number, over: object = {}, k = given.phone) => foreignRequestsEnvelope({
  ...by(iat, k), default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin"] }, { home: "shop", level: "nobody", people: [] }], until: iat + 30 * DAY, ...over })
export const follow = (iat: number, over: object = {}, k = given.phone) => followEnvelope({
  ...by(iat, k), home: "shop", persons: ["erin"], anyOwner: false, sandboxed: true, repo: "github.com/acme/*", hosts: ["one"], until: iat + 20 * DAY, ...over })
export const pattern = (iat: number, over: object = {}, k = given.phone) => patternEnvelope({ ...by(iat, k), home: "garden", pattern: "ad-hoc", until: iat + 50 * DAY, ...over })
export const mandate = (iat: number, over: object = {}, k = given.phone) => mandateEnvelope({
  ...by(iat, k), home: "garden", coordinator: "web", note: "release", until: iat + 10 * DAY, ...over })
export type Row = [string, Bytes]
export const came = (...rows: Row[]): TrustOwn => ({ state: "complete", records: rows.map(([home, raw]) => ({ home, envelope: b64u(raw) })) })
export const all = (raw: Bytes, homes = ["meadow", "garden", "shop"]): Row[] => homes.map((h) => [h, raw])
export const everything = async (iat = NOW - 100): Promise<Row[]> =>
  [...all(await approvals(iat)), ...all(await requests(iat)), ["shop", await follow(iat)], ["garden", await pattern(iat)]]

export const plan = async () => {
  const got = await readRemoval(given.api, "ann", given.phone)
  if (got.state !== "read") throw new Error(got.state)
  return got.plan
}
export const table = async () => (await plan()).parts.map((p) => [p.label, ...grouped(p.rows).map((r) => [r.homes.join(), r.now, r.without])])

type El = ReactElement<Record<string, unknown> & { children?: ReactNode }>
export function flat(node: ReactNode): El[] {
  if (Array.isArray(node)) return node.flatMap(flat)
  if (!isValidElement(node)) return []
  const el = node as El
  return typeof el.type === "function" ? flat((el.type as (p: unknown) => ReactNode)(el.props)) : [el, ...flat(el.props.children)]
}
const tree = (last = false): ReactNode => render(() => RemoveKeyDialog({ ...given.props, last }))
export const html = (last = false): string => renderToStaticMarkup(tree(last)).replaceAll("&amp;", "&")
export const buttons = (last = false) => flat(tree(last)).filter((e) => e.type === "button")
export const words = (last = false): string[] => buttons(last).map((e) => String(e.props.children))
export const click = (label: string, last = false): void => {
  const b = buttons(last).find((e) => String(e.props.children) === label)
  if (b === undefined || b.props.disabled === true) throw new Error(`no button ${label}: ${words(last).join(", ")}`)
  ;(b.props.onClick as () => void)()
}
export const read = async (last = false): Promise<void> => { await vi.waitFor(() => { expect(html(last)).not.toContain("Reading your settings") }) }
export const NOT_AS_SHOWN = "Not removed: your settings or passkeys changed meanwhile."
export const SIGN = "Sign with “Laptop” & remove"

/** Counts the prompts, and lets some of them be dismissed after the person saw them. */
export function person(): void {
  const real = soft.credentials.get
  vi.stubGlobal("navigator", { credentials: { ...soft.credentials, get: async (o: CredentialRequestOptions) => {
    const n = ++given.prompts
    given.order.push(`gesture ${n}`)
    expect(o.publicKey?.allowCredentials?.map((c) => b64u(new Uint8Array(c.id as ArrayBuffer)))).toEqual([given.laptop.credential_id]) // never the one that goes
    if (given.dismiss(n)) throw new DOMException("dismissed", "AbortError")
    return real(o)
  } } })
  let at = NOW * 1000
  vi.spyOn(Date, "now").mockImplementation(() => at += 1100) // each prompt stands for over a second: it was seen
}
