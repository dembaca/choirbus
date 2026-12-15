import { useEffect, useState, type ReactNode } from "react"
import { TrustRefused } from "../api/types"
import { PasskeyError } from "../trust/passkey"
import { SignedObjectError } from "../trust/signedobj"

/** What the person is told of a refusal or a failure; the server's own word is never guessed at. */
export function failureText(e: unknown): string {
  if (e instanceof TrustRefused) {
    return e.state === "login_stale" ? "Your login is older than 10 minutes: sign in again, then send."
      : e.state === "refused" ? "The bus refused it: you have no right to send for this home."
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
export const CODE_TEXT = "Give this code to the person another way than the text above: in person or by phone, never in a post or the same message. It is shown once and kept nowhere."

export const Field = ({ label, children }: { label: string; children: ReactNode }) =>
  <label className="homes-create__field">{label}{children}</label>

export function Step({ title, children }: { title: string; children: ReactNode }) {
  return <section className="homes-add" aria-label={title}><h3 className="homes-add__title">{title}</h3>{children}</section>
}


/** The key a person made when they accepted, kept in this browser per home: what a withdrawal and a new key are signed with. */
export interface MemberRecord { anchor: string; cred: string }
export const MEMBER_KEY = (home: string, anchor: string): string => `cb.trust.member.${anchor}.${home}`
export function loadMember(home: string, anchor: string): MemberRecord | null {
  try {
    const v = JSON.parse(localStorage.getItem(MEMBER_KEY(home, anchor)) ?? "null") as Partial<MemberRecord> | null
    return v && typeof v.anchor === "string" && typeof v.cred === "string" ? { anchor: v.anchor, cred: v.cred } : null
  } catch { return null }
}
export const saveMember = (home: string, r: MemberRecord): void => {
  try { localStorage.setItem(MEMBER_KEY(home, r.anchor), JSON.stringify(r)) } catch { /* private mode */ }
}
export const clearMember = (home: string, anchor: string): void => {
  try { localStorage.removeItem(MEMBER_KEY(home, anchor)) } catch { /* private mode */ }
}

/** The keys this browser had signed in for a person ("Add another key"), kept per anchor with the home and side
 * they went to: what "Remove a lost key" offers, since the host's own list shows only the start of an id. `sent`
 * marks one whose removal went out (the page cannot see whether the host took it). No private key. */
export interface AddedKey { cred: string; label: string; home: string; side: "owner" | "in"; sent?: boolean }
const ADDED = (anchor: string): string => `cb.trust.added.${anchor}`
const isAdded = (k: unknown): k is AddedKey => {
  const v = k as Partial<AddedKey> | null
  return typeof v?.cred === "string" && typeof v.label === "string" && typeof v.home === "string" && (v.side === "owner" || v.side === "in")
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
const same = (k: AddedKey, home: string, side: string, cred: string): boolean => k.home === home && k.side === side && k.cred === cred
export const loadAdded = (anchor: string, home: string, side: string): AddedKey[] => loadAll(anchor).filter((k) => k.home === home && k.side === side)
export const recordAdded = (anchor: string, home: string, side: "owner" | "in", k: { cred: string; label: string }): void => {
  saveAll(anchor, [...loadAll(anchor).filter((x) => !same(x, home, side, k.cred)), { ...k, home, side }])
}
export const markSent = (anchor: string, home: string, side: string, cred: string): void => {
  saveAll(anchor, loadAll(anchor).map((k) => same(k, home, side, cred) ? { ...k, sent: true } : k))
}

/** Where "Add another key" can send: an owned home on the owner side only, and a home the person is only a
 * member of on the `in` side (a home that is both is offered as the owner's: the owner's key signs there; the
 * login service would grant the `in` subject as well, so this is the page's choice, not a limit of the grant). */
export type KeyTarget = { home: string; side: "owner" | "in" }
export const keyTargets = (owned: string[], member: string[]): KeyTarget[] =>
  [...owned.map((home) => ({ home, side: "owner" as const })),
    ...member.filter((h) => !owned.includes(h)).map((home) => ({ home, side: "in" as const }))]

/** The key that signs a new key in at that target: the owner's own key at an owned home, the key made at
 * acceptance at a member home; null when this browser holds none for it. */
export function signerKeyFor(target: KeyTarget | undefined, anchor: string): string | null {
  if (target === undefined) return null
  return target.side === "owner" ? loadKey(anchor)?.cred ?? null : loadMember(target.home, anchor)?.cred ?? null
}

/** What an accepted invitation leaves in the browser: the member record for that home and nothing else.
 * The owner's stored key (`saveKey`) is never replaced by the acceptance's: her own hosts would refuse what
 * she then signs with it. */
export const recordAcceptance = (anchor: string, home: string, key: StoredKey): void => { saveMember(home, { anchor, cred: key.cred }) }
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
