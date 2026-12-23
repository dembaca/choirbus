import { useCallback, useEffect, useState } from "react"
import { KeysRefused, type ConsoleApi, type KeysView, type PersonKey } from "../api/types"
import { firstKeyEnvelope, keyAddedEnvelope } from "../trust/build"
import { b64u } from "../trust/signedobj"
import { createKey, type PinKey } from "../trust/passkey"
import { pinLine } from "../trust/pinline"
import { Field, failureText, loadKey, nowSec, Step } from "./TrustParts"

/** What the person is told of a refusal of the keys routes: the login service's word, with the one
 * rule that has a way out of its own. */
export function keysFailure(e: unknown): string {
  if (e instanceof KeysRefused) {
    if (e.status === 503) return "Keys cannot be registered yet: the operator has not set the console's relying party at the login service."
    if (e.status === 403) return "Sign in again (your login must be at most 10 minutes old), then try once more."
    if (e.rule === "relying-party") return `${e.message} Open the console at the address the operator set.`
    return e.message
  }
  return failureText(e)
}

/** Whether the passkey this browser made for the earlier page is not yet on the list: then it is offered once. */
export const isMovable = (stored: { cred: string } | null, view: KeysView | null): boolean =>
  stored !== null && view !== null && !view.keys.some((k) => k.credential_id === stored.cred)

const short = (id: string): string => (id.length > 12 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id)
const day = (t: number): string => (t > 0 ? new Date(t * 1000).toISOString().slice(0, 10) : "")

/** What a key on the list changes (dembaca, 2026-12-21; before that 2026-12-18): a host that reads the list then
 * takes only signed answers. */
export const CONSOLE_ONLY_TEXT = "Once you have added a passkey, your answers given here in the console are signed "
  + "and count as authoritative in your name; a 👍 or a reply in Mattermost no longer approves anything."
/** In place of the add button while the login is older than 10 minutes: adding or removing a key needs a fresh one. */
export const FRESH_TEXT = "Adding or removing a key needs a recent sign-in (within the last 10 minutes)."

/** The keys, one row each with its Remove, and the way to add one below them: one box. */
function KeyRows({ keys, onRemove, stale }: { keys: PersonKey[]; onRemove: (k: PersonKey) => void; stale: boolean }) {
  if (keys.length === 0) return null
  return (
    <ul className="keys-list" aria-label="Your Passkeys">
      {keys.map((k) => (
        <li key={k.credential_id} className="keys-list__row">
          <span>{k.label} ({k.alg}, {short(k.credential_id)}{k.added > 0 ? `, added ${day(k.added)}` : ""})</span>
          <button type="button" disabled={stale} onClick={() => { onRemove(k) }}>Remove</button></li>))}
    </ul>
  )
}

/** The fresh-login hint, where the add button would be. */
function FreshLogin({ freshLogin }: { freshLogin: string | undefined }) {
  return <p className="homes-note" role="note">{FRESH_TEXT} {freshLogin !== undefined && <a href={freshLogin}>Sign in again</a>}</p>
}

function AddKey({ keys, signer, setSigner, label, setLabel, loaded, onAdd }: {
  keys: PersonKey[]; signer: string; setSigner: (v: string) => void; label: string; setLabel: (v: string) => void
  loaded: boolean; onAdd: () => void
}) {
  const first = keys.length === 0
  return (
    <div className="homes-create">
      <Field label={first ? "Name of your first key (a device)" : "Name of the new key (a device)"}>
        <input type="text" maxLength={64} value={label} onChange={(e) => { setLabel(e.target.value) }} /></Field>
      {keys.length > 1 && (
        <Field label="Signed in by"><select value={signer} onChange={(e) => { setSigner(e.target.value) }}>
          {keys.map((k) => <option key={k.credential_id} value={k.credential_id}>{k.label}</option>)}</select></Field>)}
      <button type="button" className="homes-primary" disabled={label.trim() === "" || !loaded || keys.length >= 8} onClick={onAdd}>
        {first ? "Add your first key" : "Add key"}</button>
    </div>
  )
}

/** The envelope that brings `fresh` onto the list: the first key by itself, a further one signed in by `signer`. */
export async function envelopeFor(anchor: string, fresh: PinKey, signer: PersonKey | undefined, view: KeysView | null): Promise<string> {
  // the relying party and origin are the operator's (the login service states them also before a first key); the
  // address of this page only where it states none
  const rp = view?.rp_id || location.hostname
  const origin = view?.origin || location.origin
  return b64u(signer === undefined
    ? await firstKeyEnvelope({ anchor, key: fresh, rp, origin, now: nowSec() })
    : await keyAddedEnvelope({ signer: anchor, signerKey: signer.credential_id, key: fresh, now: nowSec(), rp }))
}

/** "Your Passkeys" (RT-6.55 step 4): the passkeys of the person's own that hosts accept for what they
 * sign. The list is the login service's; this page makes a passkey in the browser, signs it in (the
 * first key by itself, every further one with a key already on the list) and sends it over the console's
 * own route. A passkey this browser made for "Your key at a host" is offered once, to move it here. */
/** The owner's fixed pin line (RT-6.55 step 8): for a person who wants the console and the login
 * service to have no say over which keys a host counts. Not needed otherwise. */
export function PinLine({ anchor, view }: { anchor: string; view: KeysView | null }) {
  const [line, setLine] = useState<string | null>(null)
  useEffect(() => {
    let gone = false
    if (view === null) { setLine(null); return }
    void pinLine(anchor, view).then((l) => { if (!gone) setLine(l) })
    return () => { gone = true }
  }, [anchor, view])
  if (line === null) return null
  return (
    <details className="homes-note homes-pin">
      <summary>Pin these keys at a host (optional)</summary>
      <p>Run this in the shell that starts your agents at a host, or put it where they cannot write it, and the host counts only
        these keys, and each only while this list also holds it: the console and the login service can then take a key away
        there, never add one. A settings file takes the value after the <code>=</code> as <code>CB_OWNER_PIN</code>. A key you
        add later counts there once you set the new line.</p>
      <textarea readOnly rows={4} value={`export CB_OWNER_PIN=${line}`} aria-label="Your pin line" onFocus={(e) => { e.currentTarget.select() }} />
    </details>
  )
}

/** Under the box, once there is a key: the pin line, the removed count and the lost-device note. */
function KeyNotes({ anchor, view }: { anchor: string; view: KeysView }) {
  return (
    <>
      <PinLine anchor={anchor} view={view} />
      {view.removed.length > 0 && <p className="homes-note">{view.removed.length} removed key(s) never count again.</p>}
      <p className="homes-note">If you lose a device, remove its key here: it needs only a fresh login.</p>
    </>
  )
}

/** Tells the box around this list what the list now holds, once it was read. */
function useReported(view: KeysView | null, onView: ((view: KeysView) => void) | undefined): void {
  useEffect(() => { if (view !== null) onView?.(view) }, [view, onView])
}

export function YourKeys({ api, anchor, freshLogin, loginStale = false, onView }: {
  api: ConsoleApi; anchor: string; freshLogin?: string; loginStale?: boolean; onView?: (view: KeysView) => void
}) {
  const [view, setView] = useState<KeysView | null>(null)
  useReported(view, onView)
  const [state, setState] = useState<string | null>(null)
  const [label, setLabel] = useState("")
  const [signer, setSigner] = useState("")
  const reload = useCallback(async (): Promise<void> => {
    try { setView(await api.keysList()) } catch (e: unknown) { setState(keysFailure(e)) }
  }, [api])
  useEffect(() => { void reload() }, [reload])

  const keys = view?.keys ?? []
  // the login service refused for an old login, or the page knows it is old: the hint takes the add button's place
  const stale = loginStale || (state !== null && state.startsWith("Sign in again"))
  const signerKey = keys.find((k) => k.credential_id === signer) ?? keys[0]
  const run = (job: () => Promise<KeysView>, done: string) => (): void => {
    setState("Waiting for your passkey…")
    job().then((v) => { setView(v); setState(done) }, (e: unknown) => { setState(keysFailure(e)) })
  }
  const send = async (fresh: PinKey): Promise<KeysView> => api.keysPut(await envelopeFor(anchor, fresh, signerKey, view))
  const add = run(async () => { const v = await send(await createKey(view?.rp_id || location.hostname, anchor, label.trim())); setLabel(""); return v }, "Key added.")
  const stored = loadKey(anchor)
  const movable = isMovable(stored, view)
  const move = run(() => (stored === null ? Promise.reject(new Error("no passkey here")) : send(stored)), "Your passkey from this browser is on the list.")
  const remove = (k: PersonKey): void => {
    if (!window.confirm(`Remove "${k.label}"? Hosts stop counting it with their next update; it never comes back.`)) return
    run(() => api.keysRemove(k.credential_id), "Key removed.")()
  }
  const hasKeys = keys.length > 0 && view !== null
  return (
    <Step title="Your Passkeys">
      <p className="homes-note keys-console-only" role="note">{CONSOLE_ONLY_TEXT}</p>
      <div className="keys-box">
        <KeyRows keys={keys} onRemove={remove} stale={stale} />
        {stale
          ? <FreshLogin freshLogin={freshLogin} />
          : <AddKey keys={keys} signer={signerKey?.credential_id ?? ""} setSigner={setSigner} label={label} setLabel={setLabel} loaded={view !== null} onAdd={add} />}
      </div>
      {movable && stored !== null && !stale && (
        <p className="homes-note">This browser holds the passkey "{stored.label}" you made for a host. <button type="button" onClick={move}>Move it to Your Passkeys</button></p>)}
      {hasKeys && <KeyNotes anchor={anchor} view={view} />}
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}
