import { useCallback, useEffect, useRef, useState } from "react"
import { KeysRefused, type ConsoleApi, type KeysView, type PersonKey } from "../api/types"
import { firstKeyEnvelope, keyAddedEnvelope } from "../trust/build"
import { NoAnswer, SEND_MS, within } from "../trust/limit"
import { b64u } from "../trust/signedobj"
import { createKey, type PinKey } from "../trust/passkey"
import { pinLine } from "../trust/pinline"
import { CrossIcon, KeyIcon } from "./icons"
import { RemoveKeyDialog, type Gate } from "./RemoveKeyDialog"
import { Field, failureText, loadKey, nowSec } from "./TrustParts"
import type { Note } from "./useApprovals"

/** What the person is told of a refusal of the keys routes: the login service's word, with the one
 * rule that has a way out of its own. */
export function keysFailure(e: unknown): string {
  if (e instanceof KeysRefused) {
    if (e.status === 503) return "Keys cannot be registered yet: the operator has not set the console's relying party at the login service."
    if (e.status === 403) return LOGIN_REFUSED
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

/** The login service refused the login as older than 10 minutes: the next click gets a fresh one in a pop-up. */
export const LOGIN_REFUSED = "Login too old: try once more."

/** The keys as badges, each with its Remove. */
function KeyBadges({ keys, onRemove }: { keys: PersonKey[]; onRemove: (k: PersonKey, button?: HTMLElement) => void }) {
  return keys.map((k) => (
    <li key={k.credential_id} className="homes-person">
      <KeyIcon />
      <span title={`${k.alg}, ${short(k.credential_id)}${k.added > 0 ? `, added ${day(k.added)}` : ""}`}>{k.label}</span>
      <button type="button" className="homes-person__x" title="Remove" aria-label={`Remove ${k.label}`}
        onClick={(e) => { onRemove(k, e.currentTarget) }}><CrossIcon /></button>
    </li>
  ))
}

/** "Add passkey"; the device name (and who signs the further key in) is asked only after it was clicked, and after
 * a fresh login where the login is too old (`gate`): the passkey prompt then follows a click of its own. */
function AddKey({ asking, setAsking, keys, signer, setSigner, label, setLabel, loaded, onAdd, gate }: {
  asking: boolean; setAsking: (v: boolean) => void
  keys: PersonKey[]; signer: string; setSigner: (v: string) => void; label: string; setLabel: (v: string) => void
  loaded: boolean; onAdd: () => void; gate: (then: () => void) => void
}) {
  const full = keys.length >= 8
  if (!asking) {
    return <button type="button" disabled={full} onClick={() => { gate(() => { setAsking(true) }) }}>Add passkey</button>
  }
  return (
    <form className="keys-add" onSubmit={(e) => { e.preventDefault(); setAsking(false); onAdd() }}
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); setAsking(false) } }}>
      <input type="text" autoFocus maxLength={64} aria-label="Device name" placeholder="device name" value={label} onChange={(e) => { setLabel(e.target.value) }} />
      {keys.length > 1 && (
        <Field label="Signed in by"><select value={signer} onChange={(e) => { setSigner(e.target.value) }}>
          {keys.map((k) => <option key={k.credential_id} value={k.credential_id}>{k.label}</option>)}</select></Field>)}
      <button type="submit" className="homes-primary" disabled={label.trim() === "" || !loaded || full}>Add passkey</button>
      <button type="button" className="homes-icon" title="Cancel" aria-label="Cancel" onClick={() => { setAsking(false) }}><CrossIcon /></button>
    </form>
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
      <textarea readOnly rows={4} value={`export CB_OWNER_PIN=${line}`} aria-label="Your pin line" onFocus={(e) => { e.currentTarget.select() }} />
    </details>
  )
}

/** Tells the box around this list what the list now holds, once it was read. */
function useReported(view: KeysView | null, onView: ((view: KeysView) => void) | undefined): void {
  useEffect(() => { if (view !== null) onView?.(view) }, [view, onView])
}

/** A fresh login where one is needed (#1594): null where none is, else a pop-up that ends with null (fresh now) or
 * what stands beside the button; `force` after the login service refused the login as too old. */
export type Fresh = (force: boolean) => Promise<Note | null> | null

/** The status line under the keys, with the plain fresh login where the pop-up was blocked. */
export function KeyStatus({ state }: { state: Note | null }) {
  if (state === null) return null
  return <p className="homes-note" role="status">{state.text}{state.login && <> <a href={state.login}>Sign in again</a></>}</p>
}

const line = (text: string): Note => ({ text, login: null })

const UNSURE_TEXT = "No answer: the passkey may have been removed."

/** Takes `k` off the list and answers the list. Without an answer in time the list says it; throws where `k` still
 * stands on it, or it cannot be read: the removal may still come. */
async function removed(api: ConsoleApi, k: PersonKey): Promise<KeysView> {
  try { return await within(SEND_MS, api.keysRemove(k.credential_id), UNSURE_TEXT) } catch (e: unknown) {
    const now = e instanceof NoAnswer ? await within(SEND_MS, api.keysList()).catch(() => null) : null
    if (now === null || now.keys.some((l) => l.credential_id === k.credential_id)) throw e
    return now
  }
}

/** The key list as read or changed, the status line, and how an act runs: `gate` gets a fresh login first where
 * one is needed (`then` at once where none is: nothing awaited before a passkey prompt; `force`: the console refused
 * the login as too old), `run` shows the act's outcome and remembers a refusal of the login as too old. */
function useKeyActs(api: ConsoleApi, fresh: Fresh | undefined) {
  const [view, setView] = useState<KeysView | null>(null)
  const [state, setNote] = useState<Note | null>(null)
  const setState = (text: string): void => { setNote(line(text)) }
  const [refused, setRefused] = useState(false)
  const reload = useCallback(async (): Promise<void> => {
    try { setView(await api.keysList()) } catch (e: unknown) { setNote(line(keysFailure(e))) }
  }, [api])
  useEffect(() => { void reload() }, [reload])
  const gate: Gate = (then, force = false, not) => {
    const waiting = fresh?.(force || refused) ?? null
    if (waiting === null) { then(); return }
    waiting.then((note) => { if (note === null) { setRefused(false); then() } else { setNote(note); not?.() } },
      (e: unknown) => { setState(keysFailure(e)); not?.() })
  }
  const failed = (e: unknown): void => {
    if (e instanceof KeysRefused && e.status === 403) setRefused(true)
    setState(keysFailure(e))
  }
  const run = (job: () => Promise<KeysView>, done: string) => (): void => {
    setState("Waiting for your passkey…")
    job().then((v) => { setView(v); setState(done) }, failed)
  }
  /** Whether the key is off the list now, by the login service's word: its answer, or without one the list read anew. */
  const remove = async (k: PersonKey): Promise<boolean> => {
    setNote(null)
    try { setView(await removed(api, k)) } catch (e: unknown) { failed(e); return false }
    setState("Key removed.")
    return true
  }
  return { view, state, gate, run, remove, reload, clear: () => { setNote(null) } }
}

/** The key whose removal the dialog asks about. Once it closes, focus goes back to the button that opened it, or to the
 * keys where that one went with its key. */
function useRemoving() {
  const [removing, setRemoving] = useState<PersonKey | null>(null)
  const opener = useRef<HTMLElement | null>(null)
  const home = useRef<HTMLUListElement>(null)
  useEffect(() => {
    if (removing !== null || opener.current === null) return
    const to = opener.current.isConnected ? opener.current : home.current
    opener.current = null
    to?.focus()
  }, [removing])
  return {
    removing, home,
    ask: (k: PersonKey, button?: HTMLElement): void => { opener.current = button ?? null; setRemoving(k) },
    close: (): void => { setRemoving(null) },
    /** Closes it for something that takes the focus itself. */
    leave: (): void => { opener.current = null; setRemoving(null) },
  }
}

export function YourKeys({ api, anchor, fresh, onView, tip }: {
  api: ConsoleApi; anchor: string; fresh?: Fresh; onView?: (view: KeysView) => void
  /** The tooltip of "Your Passkeys". */
  tip?: string
}) {
  const { view, state, gate, run, remove, reload, clear } = useKeyActs(api, fresh)
  useReported(view, onView)
  const [label, setLabel] = useState("")
  const [signer, setSigner] = useState("")
  const [asking, setAsking] = useState(false)
  const { removing, home, ask, close, leave } = useRemoving()
  const keys = view?.keys ?? []
  const signerKey = keys.find((k) => k.credential_id === signer) ?? keys[0]
  const send = async (fresh: PinKey): Promise<KeysView> => api.keysPut(await envelopeFor(anchor, fresh, signerKey, view))
  const add = run(async () => { const v = await send(await createKey(view?.rp_id || location.hostname, anchor, label.trim())); setLabel(""); return v }, "Key added.")
  const stored = loadKey(anchor)
  const movable = isMovable(stored, view)
  const move = run(() => (stored === null ? Promise.reject(new Error("no passkey here")) : send(stored)), "Your passkey from this browser is on the list.")
  // the pop-up first, straight in the click, then the question (RemoveKeyDialog)
  const remover = (k: PersonKey, button?: HTMLElement): void => { gate(() => { clear(); ask(k, button) }) }
  return (
    <section className="keys" aria-label="Your Passkeys">
      <span className="home-row__label keys__label" title={tip}>Your Passkeys</span>
      <ul ref={home} tabIndex={-1} className="homes-people" aria-label="Your Passkeys">
        <KeyBadges keys={keys} onRemove={remover} />
      </ul>
      <AddKey asking={asking} setAsking={setAsking} keys={keys} signer={signerKey?.credential_id ?? ""} setSigner={setSigner} label={label} setLabel={setLabel} loaded={view !== null} onAdd={add} gate={gate} />
      {movable && stored !== null && (
        <button type="button" onClick={() => { gate(move) }}>Add "{stored.label}" from this browser</button>)}
      {keys.length > 0 && <PinLine anchor={anchor} view={view} />}
      {removing === null ? <KeyStatus state={state} /> : (
        <RemoveKeyDialog api={api} anchor={anchor} k={removing} last={keys.length === 1} gate={gate} remove={remove} reload={reload} note={state}
          onClose={close} onAdd={() => { leave(); setAsking(true) }} />)}
    </section>
  )
}
