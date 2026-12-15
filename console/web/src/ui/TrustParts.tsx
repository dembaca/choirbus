import { useEffect, useState, type ReactNode } from "react"
import { TrustRefused, type ConsoleApi } from "../api/types"
import { PasskeyError } from "../trust/passkey"
import { SignedObjectError } from "../trust/signedobj"

/** What the person is told of a refusal or a failure; the server's own word is never guessed at. */
export function failureText(e: unknown): string {
  if (e instanceof TrustRefused) {
    return e.state === "login_stale" ? "Your login is older than 10 minutes: sign in again, then send."
      : e.state === "refused" ? "The bus refused it: you have no right to send for this home (no agent of yours runs there)."
      : e.state === "not_operator" ? "Only an operator may send." : `Nothing was sent (${e.state}).`
  }
  if (e instanceof PasskeyError || e instanceof SignedObjectError) return e.message
  if (e instanceof DOMException && (e.name === "NotAllowedError" || e.name === "AbortError")) return "The gesture was cancelled."
  return e instanceof Error ? e.message : String(e)
}

/** The passkey this browser made for a person (pin form: credential id, SPKI, algorithm, label), kept per
 * anchor: one passkey can be pinned at every host, so each owner-key reuses it unless the person asks for a
 * new one. No private key is in it. */
export interface StoredKey { cred: string; pub: string; alg: "ES256" | "EdDSA" | "RS256"; label: string }
const KEY = (anchor: string): string => `cb.trust.key.${anchor}`
export function loadKey(anchor: string): StoredKey | null {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(anchor)) ?? "null") as Partial<StoredKey> | null
    return v && typeof v.cred === "string" && typeof v.pub === "string" && typeof v.label === "string"
      && (v.alg === "ES256" || v.alg === "EdDSA" || v.alg === "RS256") ? { cred: v.cred, pub: v.pub, alg: v.alg, label: v.label } : null
  } catch { return null }
}
export const saveKey = (anchor: string, k: StoredKey): void => { try { localStorage.setItem(KEY(anchor), JSON.stringify(k)) } catch { /* private mode */ } }

export const SENT_TEXT = "Sent. Whether the host takes it is the host's word: look at it with choirbus-trust there."

export const Field = ({ label, children }: { label: string; children: ReactNode }) =>
  <label className="homes-create__field">{label}{children}</label>

export function Step({ title, children }: { title: string; children: ReactNode }) {
  return <section className="homes-add" aria-label={title}><h3 className="homes-add__title">{title}</h3>{children}</section>
}


/** The keys this browser had signed in for a person ("Add another key"), kept per anchor with the home
 * they went to: what "Remove a lost key" offers, since the host's own list shows only the start of an id. `sent`
 * marks one whose removal went out (the page cannot see whether the host took it). No private key. A record
 * of 0.120.0 to 0.122.0 also has a `side`: `owner` is read as it is, `in` (a key of an invited person, at
 * another person's host) is left out, since inviting other persons is gone. */
export interface AddedKey { cred: string; label: string; home: string; sent?: boolean }
const ADDED = (anchor: string): string => `cb.trust.added.${anchor}`
const isAdded = (k: unknown): k is AddedKey => {
  const v = k as Partial<AddedKey> | null
  const side = (k as { side?: unknown } | null)?.side
  return typeof v?.cred === "string" && typeof v.label === "string" && typeof v.home === "string" && (side === undefined || side === "owner")
}
const loadAll = (anchor: string): AddedKey[] => {
  try {
    const v = JSON.parse(localStorage.getItem(ADDED(anchor)) ?? "[]") as unknown
    return Array.isArray(v) ? v.filter(isAdded) : []
  } catch { return [] }
}
const saveAll = (anchor: string, keys: AddedKey[]): void => {
  try { localStorage.setItem(ADDED(anchor), JSON.stringify(keys)) } catch { /* private mode */ }
}
const same = (k: AddedKey, home: string, cred: string): boolean => k.home === home && k.cred === cred
export const loadAdded = (anchor: string, home: string): AddedKey[] => loadAll(anchor).filter((k) => k.home === home)
export const recordAdded = (anchor: string, home: string, k: { cred: string; label: string }): void => {
  saveAll(anchor, [...loadAll(anchor).filter((x) => !same(x, home, k.cred)), { ...k, home }])
}
export const markSent = (anchor: string, home: string, cred: string): void => {
  saveAll(anchor, loadAll(anchor).map((k) => same(k, home, cred) ? { ...k, sent: true } : k))
}

/** Sends one envelope to a home's trust subject under the person's own login. */
export const sender = (api: ConsoleApi) => (home: string, raw: Uint8Array): Promise<void> =>
  api.trustSend({ home, envelope: new TextDecoder().decode(raw) })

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
