import { useEffect, useState, type ReactNode } from "react"
import { TrustRefused, type ConsoleApi } from "../api/types"
import { SEND_MS, within } from "../trust/limit"
import { PasskeyError } from "../trust/passkey"
import { SignedObjectError } from "../trust/signedobj"
import { KEYS_UNREAD, NEEDS_KEY } from "../trust/unsigned"
import type { Note } from "./useApprovals"

/** The server's reasons in words; the last two are those against a setting without a signature (RT-6.64). */
const REFUSED = new Map([
  ["login_stale", "Your login is older than 10 minutes: sign in again, then send."],
  ["refused", "The bus refused it: you have no right to send for this home (no agent of yours runs there, or the right is not there yet)."],
  ["not_operator", "Only an operator may send."],
  ["rate", "Too many at once. Send again in a minute."],
  ["owner", "Only the home's owner can change this."],
  ["passkey", NEEDS_KEY],
  ["keys_unread", KEYS_UNREAD],
])

/** What the person is told of a refusal or a failure; the server's own word is never guessed at. */
export function failureText(e: unknown): string {
  if (e instanceof TrustRefused) return REFUSED.get(e.state) ?? `Nothing was sent (${e.state}).`
  if (e instanceof PasskeyError || e instanceof SignedObjectError) return e.message
  if (e instanceof DOMException && (e.name === "NotAllowedError" || e.name === "AbortError")) return "The gesture was cancelled."
  return e instanceof Error ? e.message : String(e)
}

/** The passkey this browser made for a person before 0.130.0 (pin form: credential id, SPKI, algorithm, label),
 * kept per anchor by the earlier step "Your key at a host": "Your Passkeys" offers to move it onto the list, and a
 * follow signs with it while the list cannot be read. No private key is in it. */
export interface StoredKey { cred: string; pub: string; alg: "ES256" | "EdDSA" | "RS256"; label: string }
const KEY = (anchor: string): string => `cb.trust.key.${anchor}`
export function loadKey(anchor: string): StoredKey | null {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(anchor)) ?? "null") as Partial<StoredKey> | null
    return v && typeof v.cred === "string" && typeof v.pub === "string" && typeof v.label === "string"
      && (v.alg === "ES256" || v.alg === "EdDSA" || v.alg === "RS256") ? { cred: v.cred, pub: v.pub, alg: v.alg, label: v.label } : null
  } catch { return null }
}

export const Field = ({ label, children }: { label: string; children: ReactNode }) =>
  <label className="homes-create__field">{label}{children}</label>

export function Step({ title, children }: { title: string; children: ReactNode }) {
  return <section className="homes-add" aria-label={title}><h3 className="homes-add__title">{title}</h3>{children}</section>
}

/** What a signing said, with the plain fresh login where the pop-up was blocked. */
export function NoteLine({ note }: { note: Note | null }) {
  if (note === null) return null
  return <p className="homes-note homes-card__note" role="status">{note.text}{note.login && <> <a href={note.login}>Sign in again</a></>}</p>
}

/** #1883: the act already sent its own record once more after the wait a 429 named, and a 429 came again. The run
 * stops at this row (signRun maps it), which stays open, so the next click asks it — never a loop, and no second
 * gesture by itself. */
export class RateStopped extends Error {}

/** Sends one envelope to a home's trust subject under the person's own login. A 429 that names its wait in
 * `Retry-After` (#1883): the same envelope goes once more after that wait — the same record, the same `iat`, no
 * new gesture — and a 429 again stops the run at the row (`RateStopped`). Without the digit the refusal stands. */
export const sender = (api: ConsoleApi) => async (home: string, raw: Uint8Array): Promise<void> => {
  const send = (): Promise<void> =>
    within(SEND_MS, api.trustSend({ home, envelope: new TextDecoder().decode(raw) }))
  let wait = 0
  try {
    await send()
    return
  } catch (e: unknown) {
    if (!(e instanceof TrustRefused)) throw e
    wait = e.retryAfter
    if (wait === 0) throw e
  }
  await new Promise((done) => setTimeout(done, wait * 1000))
  try {
    await send()
  } catch (e: unknown) {
    if (e instanceof TrustRefused && e.status === 429) throw new RateStopped(failureText(e))
    throw e
  }
}

export const nowSec = (): number => Math.floor(Date.now() / 1000)

/** The clock in milliseconds, renewed every `every` ms so a notice that depends on it updates by itself. */
export function useNow(every = 15_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => { setNow(Date.now()) }, every)
    return () => { clearInterval(t) }
  }, [every])
  return now
}
