// Signing an answer on the Asks page (RT-6.56, ADR-022 point 2): the page holds what a signed
// approval needs of the person (their anchor, their listed passkeys and the relying party id, the
// session key's store) and makes the proof for a classed ask's yes. An ask without a class, an
// `approach` ask and a refusal ask for nothing: no gesture, no proof, the answer goes as before.
import { KeyIcon } from "./icons"
import { Info } from "./Info"
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react"
import type { AnswerChoice, Ask, ConsoleApi, Operator, PersonKey } from "../api/types"
import { cap } from "./text"
import { needsProof, proofFor, signedFields, type Signing } from "../trust/approve"
import { browserSessionStore, type SessionStore } from "../trust/sessionStore"

/** What the answer box asks of the page: the proof for a choice (null: none needed), and the
 * person's listed passkeys (for a `host` ask with more than one, which one this browser holds). */
export interface Signer {
  anchor: string
  proof(ask: Ask, choice: AnswerChoice, card: string, hostKey: string | null): Promise<string | null>
  keys(): Promise<PersonKey[]>
}

export const SignerContext = createContext<Signer | null>(null)

const HOST_KEY = "choirbus.approve.key."   // + anchor: the passkey this browser signed a host approval with

/** The page's signer for `operator` (null without an anchor: the login's record is not read yet).
 * The key list is read once, when a classed ask is first answered. */
export function useSigner(api: ConsoleApi, operator: Operator | null, asks: readonly Ask[],
                          store: SessionStore = browserSessionStore): Signer | null {
  const anchor = operator?.anchor ?? ""
  const homes = useMemo(() => [...new Set(asks.map((a) => a.home))].sort(), [asks])
  const homesRef = useRef(homes)
  homesRef.current = homes
  return useMemo(() => {
    if (!anchor) return null
    let listed: Promise<{ rp: string; keys: PersonKey[] }> | null = null
    const read = () => {
      listed ??= api.keysList().then((v) => ({ rp: v.rp_id, keys: v.keys }))
      listed.catch(() => { listed = null })   // a failed read is tried again at the next answer
      return listed
    }
    return {
      anchor,
      async keys() { return (await read()).keys },
      async proof(ask, choice, card, hostKey) {
        if (!needsProof(ask, choice)) return null
        listed = null   // the list as it is now: a key removed on "Your Passkeys" no longer signs
        const { rp, keys } = await read()
        if (!rp) throw new Error("no passkey is listed for you: add one on the Manage page, under \"Your Passkeys\"")
        const signing: Signing = { anchor, rp, keys: keys.map((k) => k.credential_id), store, homes: homesRef.current }
        return await proofFor({ ask, choice, card }, signing, hostKey)
      },
    }
  }, [api, anchor, store])
}

/** The signer of the page, and for a `host` ask the passkey that signs it: the one this browser
 * signed with before, else the first listed; with more than one listed, a choice beside the buttons. */
export function useAskSigning(ask: Ask): { sign: Signer | null; hostKey: string | null; pick: Picker | null } {
  const sign = useContext(SignerContext)
  return { sign, ...useHostKey(sign, ask.typed?.class === "host") }
}

/** Which passkey signs what takes the passkey itself (a `host` ask, a permission prompt's verdict): the
 * one this browser signed with before, else the first listed; with more than one, a choice. */
export function useHostKey(sign: Signer | null, host: boolean): { hostKey: string | null; pick: Picker | null } {
  const [keys, setKeys] = useState<PersonKey[]>([])
  const [chosen, setChosen] = useState<string | null>(null)
  useEffect(() => {
    if (!host || sign === null) return
    let gone = false
    sign.keys().then((k) => { if (!gone) setKeys(k) }, () => {})
    return () => { gone = true }
  }, [host, sign])
  const slot = HOST_KEY + (sign?.anchor ?? "")
  const hostKey = host ? chosen ?? fallbackKey(keys, readRemembered(slot)) : null
  const pick = host && keys.length > 1 ? {
    keys, value: hostKey ?? "",
    onPick: (cred: string) => {
      setChosen(cred)
      rememberKey(slot, cred)
    },
  } : null
  return { hostKey, pick }
}

/** The passkey this browser signed a host approval with before (null: none, or no storage). */
function readRemembered(slot: string): string | null {
  return typeof localStorage === "undefined" ? null : localStorage.getItem(slot)
}

function rememberKey(slot: string, cred: string): void {
  try { localStorage.setItem(slot, cred) } catch { /* private mode: not kept */ }
}

/** The remembered key while it is listed, else the first listed. */
function fallbackKey(list: readonly PersonKey[], remembered: string | null): string | null {
  return list.find((k) => k.credential_id === remembered)?.credential_id ?? list[0]?.credential_id ?? null
}

/** What the answer box signs with (RT-6.56): null for an ask without a class (a plain answer, no gesture;
 * a host before 0.125.0), else the signer's proof, or a refusal while the login's anchor is not known. */
export type Sign = (choice: AnswerChoice, card: string) => Promise<string | null>

export function useAnswerSign(ask: Ask): { sign: Sign | null; pick: Picker | null } {
  const signing = useAskSigning(ask)
  const signer = signing.sign
  const sign: Sign | null = !ask.typed ? null
    : signer ? (choice, shownCard) => signer.proof(ask, choice, shownCard, signing.hostKey)
      : async (choice) => {
        if (needsProof(ask, choice)) throw new Error("your login's anchor is not known yet")
        return null
      }
  return { sign, pick: signing.pick }
}

/** What the answer box says before its buttons: the hint, what a yes signs, the passkey choice. */
export function AskSigns({ ask, pick }: { ask: Ask; pick: Picker | null }) {
  const hint = signHint(ask)
  return (<>
    {hint && <p className="ask__signs"><Info text={hint} icon={<KeyIcon />} /></p>}
    <SignedWhat ask={ask} />
    {pick && <HostKeyPick pick={pick} />}
  </>)
}

export interface Picker { keys: PersonKey[]; value: string; onPick: (cred: string) => void }

/** "Sign with": which of the person's passkeys signs a `host` approval (the approval names it). */
export function HostKeyPick({ pick }: { pick: Picker }) {
  return (
    <label className="ask__signwith">Sign with{" "}
      <select value={pick.value} onChange={(e) => { pick.onPick(e.target.value) }}>
        {pick.keys.map((k) => <option key={k.credential_id} value={k.credential_id}>{k.label}</option>)}
      </select>
    </label>
  )
}

/** What a yes signs, beside the buttons: the fields the signed approval holds, as it holds them, under a closed
 * "Details" (dembaca, 2026-12-21): the line "This counts as your approval of" stays in view, the hint above is an
 * icon with the sentence in its tooltip. */
export function SignedWhat({ ask }: { ask: Ask }) {
  const fields = signedFields(ask)
  if (fields.length === 0) return null
  return (
    <details className="ask__details">
      <summary>Details</summary>
      <dl className="ask__signed" aria-label="What a yes signs">
        {fields.map(([k, v]) => <div key={k}><dt>{cap(k)}</dt><dd>{v === "" ? "—" : v}</dd></div>)}
      </dl>
    </details>
  )
}

/** What the answer box says before a gesture: the class of the ask and what the person's step is. */
export function signHint(ask: Ask): string | null {
  switch (ask.typed?.class) {
    case "effect": return "A yes here is signed by your session key: one passkey gesture every 8 hours, then a click."
    case "host": return "A yes here is signed with your passkey: your system's dialog asks for it."
    default: return null
  }
}
