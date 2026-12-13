import type { ReactNode } from "react"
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

/** The owner's key per home, kept in this browser only: the credential and the anchor the host pinned. */
export interface OwnerRecord { anchor: string; cred: string }
export const KEY = (home: string): string => `cb.trust.owner.${home}`
export function loadOwner(home: string): OwnerRecord | null {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(home)) ?? "null") as Partial<OwnerRecord> | null
    return v && typeof v.anchor === "string" && typeof v.cred === "string" ? { anchor: v.anchor, cred: v.cred } : null
  } catch { return null }
}
export const saveOwner = (home: string, r: OwnerRecord): void => { try { localStorage.setItem(KEY(home), JSON.stringify(r)) } catch { /* private mode */ } }

export const SENT_TEXT = "Sent. Whether the host takes it is the host's word: look at it with choirbus-trust there."
export const CODE_TEXT = "Give this code to the person another way than the text above: in person or by phone, never in a post or the same message. It is shown once and kept nowhere."

export const Field = ({ label, children }: { label: string; children: ReactNode }) =>
  <label className="homes-create__field">{label}{children}</label>

export function Step({ title, children }: { title: string; children: ReactNode }) {
  return <section className="homes-add" aria-label={title}><h3 className="homes-add__title">{title}</h3>{children}</section>
}


/** The key a person made when they accepted, kept in this browser per home: what a withdrawal and a new key are signed with. */
export interface MemberRecord { anchor: string; cred: string }
export const MEMBER_KEY = (home: string): string => `cb.trust.member.${home}`
export function loadMember(home: string): MemberRecord | null {
  try {
    const v = JSON.parse(localStorage.getItem(MEMBER_KEY(home)) ?? "null") as Partial<MemberRecord> | null
    return v && typeof v.anchor === "string" && typeof v.cred === "string" ? { anchor: v.anchor, cred: v.cred } : null
  } catch { return null }
}
export const saveMember = (home: string, r: MemberRecord): void => {
  try { localStorage.setItem(MEMBER_KEY(home), JSON.stringify(r)) } catch { /* private mode */ }
}
export const nowSec = (): number => Math.floor(Date.now() / 1000)
