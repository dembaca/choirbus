// The states of the signed settings read back (RT-6.52 step 1f), for the mock in development: open the page with
// `?own=set`, `ended`, `elsewhere`, `reading` or `unread`; without it nothing was ever set. The records are really
// signed, with a key made for the page, so the page judges them as it does the bus's.
import { envelope } from "../trust/build"
import { b64u, canonical, encode, type Bytes, type Json } from "../trust/signedobj"
import type { KeysView, TrustOwn, TrustRetry } from "./types"

export const OWN_STATES = ["unset", "set", "ended", "elsewhere", "reading", "unread"] as const
export type OwnState = (typeof OWN_STATES)[number]

const DAY = 86400, CRED = b64u(new Uint8Array(16).fill(7))
const RSA = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }
const sha256 = async (data: Bytes): Promise<Bytes> => new Uint8Array(await crypto.subtle.digest("SHA-256", data))

/** What `?own=` names; "unset" for anything else. */
export const ownState = (search: string): OwnState => {
  const asked = new URLSearchParams(search).get("own")
  return OWN_STATES.find((s) => s === asked) ?? "unset"
}

interface Signer { pair: CryptoKeyPair; rp: string; origin: string; anchor: string }

/** One record as a passkey signs it. */
async function record({ pair, rp, origin, anchor }: Signer, kind: string, body: Record<string, Json>, iat: number): Promise<string> {
  const obj = { v: 1, kind, signer: anchor, signer_key: CRED, iat, exp: iat + 7 * DAY, nonce: b64u(crypto.getRandomValues(new Uint8Array(16))), ...body }
  const challenge = b64u(await sha256(encode(obj)))
  const client = canonical({ type: "webauthn.get", challenge, origin, crossOrigin: false })
  const auth = Uint8Array.of(...await sha256(new TextEncoder().encode(rp)), 0x05, 0, 0, 0, 1)
  const signature = new Uint8Array(await crypto.subtle.sign(RSA, pair.privateKey, Uint8Array.of(...auth, ...await sha256(client))))
  return b64u(envelope(obj, { assertion: { authenticator_data: b64u(auth), client_data_json: b64u(client), signature: b64u(signature) } }))
}

export interface MockOwn { keys: () => Promise<KeysView | null>; own: () => Promise<TrustOwn>; retry: () => Promise<TrustRetry>; stated: number | null }

/** `home`: the one home the records went to, with one approved person. */
export function mockOwn(state: OwnState, { anchor, home, person }: { anchor: string; home: string; person: string }): MockOwn {
  const now = Math.floor(Date.now() / 1000), iat = state === "ended" ? now - 40 * DAY : now - DAY
  const signs = state === "set" || state === "ended" || state === "elsewhere"
  const made = signs
    ? crypto.subtle.generateKey({ ...RSA, modulusLength: 2048, publicExponent: Uint8Array.of(1, 0, 1) }, true, ["sign", "verify"]) : null
  let tries = 0
  return {
    stated: state === "elsewhere" ? now : null,
    async keys() {
      if (made === null) return null
      const spki = new Uint8Array(await crypto.subtle.exportKey("spki", (await made).publicKey))
      return { rp_id: "localhost", origin: "http://localhost", removed: [],
        keys: [{ credential_id: CRED, alg: "RS256", public_key: b64u(spki), label: "laptop", added: iat }] }
    },
    async own() {
      if (made === null) {
        const answer = { unset: "complete", reading: "reading", unread: "unreadable" } as const
        return { state: answer[state as keyof typeof answer], records: [] }
      }
      const by = { pair: await made, rp: "localhost", origin: "http://localhost", anchor }, until = iat + 30 * DAY
      return { state: "complete", records: await Promise.all([
        record(by, "chat-approvals", { default: "most", homes: [], until }, iat),
        record(by, "foreign-requests", { default: "approved", homes: [{ home, level: "approved", people: [person] }], until }, iat),
      ].map(async (r) => ({ home, envelope: await r }))) }
    },
    retry: () => Promise.resolve(++tries > 2 ? "later" : "waiting"),
  }
}
