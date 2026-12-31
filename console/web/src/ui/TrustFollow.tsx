import { useEffect, useRef, useState, type ReactNode } from "react"
import type { MemberParts } from "./ApprovalsHome"
import { gated } from "./useMyAgents"
import { BotIcon, PencilIcon } from "./icons"
import { NotSigned } from "./NotSigned"
import { NoAgentHere } from "./NoAgentHere"
import { TrustRefused, type ConsoleApi, type KeysView, type MemberHome, type MyAgent, type Operator } from "../api/types"
import { followEnvelope } from "../trust/build"
import { followNumber, loadFollows, nextFollowIat, onFollows, saveFollow, type FollowChoice, type SavedFollow } from "../trust/followStore"
import { alone } from "../trust/alone"
import { approvalKeys } from "../trust/approvalKeys"
import { KeysChanged, keyState, stillNever, UNSIGNED, unsignedMark, type KeyState, type SignerKey, type Unsigned } from "../trust/unsigned"
import { endsFollow } from "../trust/ownSettings"
import { FOLLOW_MAX, FOLLOW_REPO_MAX, TERM_MAX } from "../trust/signedobj"
import { Chip, RowButton } from "./Homes"
import type { LostHomes } from "./ownRead"
import { CHANGED_TEXT } from "./standing"
import { stillListed } from "./stillListed"
import { useLeft } from "./useLeft"
import { freshFirst, popsUp, type Fresh } from "./freshLogin"
import { gestureText } from "./signRun"
import type { Note } from "./useApprovals"
import { Field, failureText, loadKey, nowSec, sender } from "./TrustParts"

export { loadFollows, saveFollow, type FollowChoice, type SavedFollow } from "../trust/followStore"

export const FOLLOW_LABEL = "Accept tasks from"
export const FOLLOW_DEFAULT: FollowChoice = { on: false, whose: "owner", sandboxed: true, repo: "", hosts: "" }

/** The home's owner is no longer the person the record this browser signed names, so no host follows there
 * any more (RT-6.54 step 4): true until the person follows the new owner or says "Leave it" for that owner.
 * "The home's owner, whoever it is" follows the home and never ends this way. */
export function followEnded(s: SavedFollow | undefined, ownerAnchor: string | undefined, now: number): boolean {
  return s !== undefined && s.on && s.whose === "owner" && now < s.until && ownerAnchor !== undefined
    && s.owner !== ownerAnchor && s.left !== ownerAnchor
}

/** Host names as typed, split at commas and blanks, lower case, each once. */
export function hostsOf(text: string): string[] {
  return [...new Set(text.toLowerCase().split(/[\s,]+/).filter((h) => h !== ""))]
}

/** The repo pattern as typed, in the record's form: lower case, no blanks around it. */
export const repoOf = (text: string): string => text.trim().toLowerCase()

/** Why the choice cannot be signed, or null: the rules the record itself has (`signedobj`), said before a gesture. */
export function followProblem(c: FollowChoice, ownerAnchor: string | undefined): string | null {
  if (!c.on) return null // the end of a follow names nobody and has no condition
  if (c.whose === "any" && !c.sandboxed) return "Accepting from the home's owner, whoever it is, needs \"Sandboxed only\"."
  if (c.whose === "owner" && !ownerAnchor) return "The owner's anchor is not known here (the owner has not logged in over the bus yet, or the login service is older than 0.123.0): choose the home's owner, whoever it is, or wait."
  if (repoOf(c.repo).length > FOLLOW_REPO_MAX) return `The repo pattern is longer than ${FOLLOW_REPO_MAX} characters.`
  if (!/^[a-z0-9._~/*-]*$/.test(repoOf(c.repo))) return "The repo pattern takes letters, digits and . _ ~ / - with * for any run of them, as in github.com/acme/*."
  if (hostsOf(c.hosts).length > FOLLOW_MAX) return `At most ${FOLLOW_MAX} hosts.`
  if (hostsOf(c.hosts).some((x) => x.length > 128)) return "A host name has at most 128 characters."
  return null
}

/** A row's "Tasks from": what this browser signed for the home, as of `now` (seconds). `value` is who gives
 * tasks, `until` the last day of a follow that holds, `why` what ended one. `to` and `mark`: of a follow without a
 * signature. */
export interface FollowLook {
  value: "Off" | "Coordinator" | "—"; until?: string; why?: string; to?: "Coordinator"; mark?: Unsigned | null
  /** It ended with the passkey that signed it (#1768): "Sign" opens the form. */
  removed?: true
}
export function followLook(s: SavedFollow | undefined, ownerAnchor: string | undefined, now: number): FollowLook {
  if (s === undefined || !s.on) return { value: "Off" }
  const day = new Date(s.until * 1000).toISOString().slice(0, 10)
  if (now >= s.until) return { value: "Off", why: `expired ${day}` }
  // an owner change (ADR-023's handover, an administrator's new owner) ends a follow that names a person
  if (s.whose === "owner" && ownerAnchor !== undefined && s.owner !== ownerAnchor) return { value: "Off", why: "new owner" }
  return { value: "Coordinator", until: day }
}

/** The same for a follow this browser sent without a signature (RT-6.64): it holds while the person never had a
 * passkey, is Off from the first one until it is signed, and is unknown while the key list is not read. */
export function unsignedLook(look: FollowLook, s: SavedFollow | undefined, keys: KeyState): FollowLook {
  const mark = unsignedMark(s?.unsigned, keys)
  if (mark === null || look.value === "Off") return look
  return keys === "never" ? { ...look, mark } : { value: keys === "unread" ? "—" : "Off", to: "Coordinator", mark }
}

/** The same where the home's newest record, number `lost`, is by a passkey the person removed since (#1768): the hosts
 * follow nobody there until one is signed anew. A copy kept since is by another one; an older copy does not say what
 * ended, so nothing of it is offered. */
export function removedLook(look: FollowLook, s: SavedFollow | undefined, lost: number | undefined): FollowLook {
  if (look.value !== "Coordinator" || lost === undefined || followNumber(s) > lost) return look
  const off = { value: "Off", why: "passkey removed" } as const
  return isOlder(s, lost) ? off : { ...off, to: "Coordinator", removed: true }
}

/** Whether a kept follow is older than the home's newest one, number `lost`, by a passkey removed since. */
const isOlder = (s: SavedFollow | undefined, lost: number | undefined): boolean => s !== undefined && followNumber(s) < (lost ?? 0)

export const REPO_NOTE = "The repo pattern is compared with the whole git remote as host/path (github.com/acme/* for every repo of acme, github.com/acme/app for one); * stands for any run of characters. A filter, not a boundary: an agent can change its git remote. \"Sandboxed only\" and the hosts are what your host's own server states."

/** The button's word: with the switch off, saving sends the record that ends the follow, and says so. */
export const saveLabel = (c: FollowChoice, unsigned = false): string =>
  `${c.on ? "Save" : "Stop"}${unsigned ? "" : " with passkey"}`

/** The passkey a follow is signed with and its relying party id, or why none can sign. `unsigned`: the person never
 * had one, so the two settings of RT-6.64 go out without a signature; anything else does not. */
export interface FollowSigner { key: string | null; rp: string; why: string | null; unsigned?: true }

export const NO_PASSKEY = "No passkey of yours is listed, so nothing can be signed here: add one under \"Your Passkeys\" first."
export const LIST_UNREAD = "Your key list could not be read, and this browser holds no passkey of yours: reload the page to try again."

/** Of the listed keys the one this browser made, else the first. */
function keyToSignWith(listed: string[], stored: string | null): string | null {
  return listed.find((k) => k === stored) ?? listed[0] ?? null
}

/** The signer from the login service's key list (RT-6.55), as the Asks page takes it: the key this browser
 * made before 0.130.0 while it is listed, else the first listed. With the list unread (`view` null) the key
 * this browser made stands in, at this page's own address. */
export function followSignerOf(view: Pick<KeysView, "rp_id" | "keys"> & Partial<Pick<KeysView, "removed">> | null, stored: string | null, here: string): FollowSigner {
  if (view === null) return { key: stored, rp: here, why: stored === null ? LIST_UNREAD : null }
  const key = keyToSignWith(view.keys.map((k) => k.credential_id), stored)
  const unsigned = keyState(view, stored) === "never" ? { unsigned: true as const } : {}
  return { key, rp: view.rp_id || here, why: key === null ? NO_PASSKEY : null, ...unsigned }
}

/** The signer of the approvals' settings, "Require Signed Approvals" and "Accept foreign requests from": a key that
 * counts for approvals, the surest first, else as `followSignerOf`. */
export function approvalsSignerOf(view: KeysView | null, stored: string | null, here: string): FollowSigner {
  if (view === null) return followSignerOf(null, stored, here)
  const { sure, maybe } = approvalKeys(view)
  return followSignerOf({ ...view, keys: [sure, maybe, view.keys].find((of) => of.length > 0) ?? [] }, stored, here)
}

/** What a follow or a `foreign-requests` record goes out with, null where nothing can send one. */
export const ownSignerKey = (s: FollowSigner | null): SignerKey | null => s?.unsigned ? UNSIGNED : s?.key ?? null

/** Reads the key list now: a key removed on "Your Passkeys" no longer signs a follow. */
export async function readFollowSigner(api: ConsoleApi, anchor: string, here: string): Promise<FollowSigner> {
  const stored = loadKey(anchor)?.cred ?? null
  try { return followSignerOf(await api.keysList(), stored, here) } catch { return followSignerOf(null, stored, here) }
}

/** The signer of an open follow form: by the key list the page holds (`view`), so a key that went from it signs nothing.
 * Without one it is read when the form opens and when the page learns of a passkey; null while that runs. */
function useFollowSigner(api: ConsoleApi, anchor: string, keys: KeyState, view: KeysView | null): [FollowSigner | null, (s: FollowSigner) => void] {
  const [got, setGot] = useState<{ view: KeysView | null; signer: FollowSigner } | null>(null)
  useEffect(() => {
    if (view !== null) return undefined
    let gone = false
    void readFollowSigner(api, anchor, location.hostname).then((signer) => { if (!gone) setGot({ view, signer }) })
    return () => { gone = true }
  }, [api, anchor, keys, view])
  const set = (signer: FollowSigner): void => { setGot({ view, signer }) }
  if (got !== null && got.view === view) return [got.signer, set]
  return [view === null ? null : followSignerOf(view, loadKey(anchor)?.cred ?? null, location.hostname), set]
}

/** The conditions a record states: none where the follow ends. */
function conditionsOf(c: FollowChoice, owner: string) {
  if (!c.on) return { persons: [], anyOwner: false, sandboxed: false, repo: "", hosts: [] }
  const anyOwner = c.whose === "any"
  return { persons: anyOwner ? [] : [owner], anyOwner, sandboxed: c.sandboxed, repo: repoOf(c.repo), hosts: hostsOf(c.hosts) }
}

const ANY_OWNER = "Home owner (whoever it is)"
const ownerNow = (name: string): string => `${name} (the owner now)`
const SANDBOXED = "Sandboxed only"

/** All that the record of a follow says, one text each, in the form's words and as it goes into the record; repo and
 * hosts only where set. `ownerName`: the person it names. */
export function followSays(c: FollowChoice, ownerName: string): string[] {
  const { anyOwner, sandboxed, repo, hosts } = conditionsOf(c, "")
  return [
    `Coordinator: ${anyOwner ? ANY_OWNER : ownerNow(ownerName)}`, `${SANDBOXED}: ${sandboxed ? "yes" : "no"}`,
    ...(repo === "" ? [] : [`Repo: ${repo}`]), ...(hosts.length === 0 ? [] : [`Hosts: ${hosts.join(", ")}`]),
  ]
}

/** Builds the record for `choice`, has the passkey sign it (or, for a person who never had one, asks the key list
 * once more), sends it to the home's trust subject and only then keeps what was sent in this browser; a cancelled
 * gesture or a refused send keeps nothing. The person followed is named by `owner_anchor` exactly as the login
 * service gave it: the hosts compare it as it is. `check` runs between the gesture and the sending, and throws where
 * the record must not go out any more. */
export async function signFollow(i: {
  api: ConsoleApi; anchor: string; signerKey: SignerKey; home: MemberHome; choice: FollowChoice; now: number; rp: string
  check?: () => void
  /** A number the record goes above: of one by a passkey removed since. */
  above?: number
}): Promise<SavedFollow> {
  const c = i.choice, owner = i.home.owner_anchor ?? ""
  const iat = Math.max(nextFollowIat(loadFollows(i.anchor)[i.home.name], i.now), (i.above ?? 0) + 1), until = iat + TERM_MAX
  // nothing is awaited before a gesture: the browser asks for the passkey only right after a click
  if (i.signerKey === UNSIGNED) await stillNever(i.api, loadKey(i.anchor)?.cred ?? null)
  const says = conditionsOf(c, owner)
  const raw = await followEnvelope({ signer: i.anchor, signerKey: i.signerKey, home: i.home.name, now: iat, until, rp: i.rp, ...says })
  return alone(i.anchor, async () => {
    await stillListed(i.api, i.signerKey, { ends: endsFollow({ persons: says.persons, owner: says.anyOwner ? "any" : "named" }) })
    i.check?.()
    await sender(i.api)(i.home.name, raw)
    const { on, whose, sandboxed, repo, hosts } = c // no mark of an earlier record
    const s: SavedFollow = { on, whose, sandboxed, repo, hosts, until, owner, ...(i.signerKey === UNSIGNED ? { unsigned: true } : {}) }
    saveFollow(i.anchor, i.home.name, s)
    return s
  })
}

/** What a follow form needs of its row. */
interface FollowTo {
  api: ConsoleApi; anchor: string; home: MemberHome; keys: KeyState
  /** The key list as the page holds it now; null or none: not read. */
  view?: KeysView | null
  /** The person's own records are being read: a newer follow than the kept one may still come, so none is saved yet. */
  reads?: boolean
  /** The number of the home's newest follow, where it is by a passkey removed since (#1768). */
  lost?: number | undefined
  onSaved: (s: SavedFollow) => void; onKeys?: (view: KeysView) => void
  /** The login the record goes under: older than the 10 minutes, its fresh one comes before the passkey (#1812). */
  fresh?: Fresh
}

const sentText = (on: boolean): string => on
  ? "Sent. Your agents accept tasks from this coordinator from their next look."
  : "Sent. Your agents no longer accept tasks from this coordinator."

/** The answer a failed send gets: a changed key list is taken, then the gesture's text —
 * a refusal that carries a fresh login's link shows it as a note with nothing in the state, else the text
 * stands as the state. */
function answerFailure(e: unknown, byClick: boolean, began: number, changed: (view: KeysView | null) => void,
  setState: (s: string | null) => void, setNote: (n: Note | null) => void): void {
  if (e instanceof KeysChanged) changed(e.view)
  const text = gestureText(e, { byClick, ms: Date.now() - began })
  // a login that ran out during the gesture: the refusal carries the fresh one's link
  if (e instanceof TrustRefused && e.login !== null) { setState(null); setNote({ text, login: e.login }) } else setState(text)
}

/** The follow's sending: the signer from the key list, one passkey request at a time, the outcome as a line. */
export function useFollowSave(to: FollowTo) {
  const { api, anchor, home, keys, view = null, reads = false, lost, onSaved, onKeys } = to
  const left = useLeft(), latest = useRef(to)
  latest.current = to
  const [state, setState] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // why no fresh login came, with the plain one where the pop-up was blocked
  const [note, setNote] = useState<Note | null>(null)
  const [signer, setSigner] = useFollowSigner(api, anchor, keys, view)
  const signerKey = ownSignerKey(signer)
  const signs = useRef(signerKey)
  signs.current = signerKey
  const unsigned = signerKey === UNSIGNED
  // a list that could not be read says nothing of the signer: it stays, and the next click asks anew
  const changed = (view: KeysView | null): void => {
    if (view === null) return
    setSigner(followSignerOf(view, loadKey(anchor)?.cred ?? null, location.hostname))
    onKeys?.(view)
  }
  // the follow the form was drawn from, by its number: a newer one that came since is shown before it is replaced
  const kept = (): number => followNumber(loadFollows(anchor)[home.name])
  const drawn = useRef(kept())
  const same = (): boolean => !left() && kept() === drawn.current && signs.current === signerKey
    && latest.current.anchor === anchor && latest.current.home.owner_anchor === home.owner_anchor
  /** False where nothing was sent, since the follow, the home's owner, the person or the passkey that signs is another
   * one than the form was drawn from: asked at the click and again after the gesture. */
  const save = async (c: FollowChoice): Promise<boolean> => {
    if (signerKey === null || busy || reads) return true
    const changedNow = (): boolean => { drawn.current = kept(); setState(CHANGED_TEXT); return false }
    if (!same()) return changedNow()
    setState(null)
    setNote(null)
    // before the passkey (#1812): a login older than 10 minutes would have the send refused after the gesture
    // own window block, not `loginWindow`: `same()` is checked before and after the pop-up, and a change stops with changedNow()'s words (#1892)
    const byClick = !popsUp(latest.current.fresh)
    if (!await freshFirst(api, latest.current.fresh, { setBusy, setNote })) return true
    if (!same()) return changedNow()
    const began = Date.now()
    let holds = true
    const check = (): void => { holds = same(); if (!holds) throw new Error(CHANGED_TEXT) }
    setBusy(true) // one gesture at a time: a second click starts no second passkey request
    setState(unsigned ? null : "Waiting for your passkey…")
    try {
      const sent = await signFollow({ api, anchor, signerKey, home, choice: c, now: nowSec(), rp: signer?.rp ?? location.hostname, check, above: lost })
      onSaved(loadFollows(anchor)[home.name] ?? sent) // another tab may have kept a newer one
      drawn.current = kept()
      setState(sentText(c.on))
    } catch (e: unknown) {
      answerFailure(e, byClick, began, changed, setState, setNote)
    }
    setBusy(false)
    return holds || changedNow()
  }
  return { state, note, busy, save, unsigned, ready: signerKey !== null && !reads, why: unsigned ? null : signer?.why }
}

/** Whether a condition differs from what a new follow has: then the folded conditions stand open. */
export const conditionsSet = (c: FollowChoice): boolean =>
  c.whose !== FOLLOW_DEFAULT.whose || c.sandboxed !== FOLLOW_DEFAULT.sandboxed || repoOf(c.repo) !== "" || hostsOf(c.hosts).length > 0

/** The conditions of a follow, folded while every one has its default (they are part of the signed record). */
function Conditions({ h, c, set, ownerName, locked }: {
  h: string; c: FollowChoice; set: (patch: Partial<FollowChoice>) => void; ownerName: string
  /** A save runs (#1812): nothing is changed under it. */
  locked: boolean
}) {
  const [opened, setOpened] = useState(false)
  return (
    <details className="homes-follow" open={opened || conditionsSet(c)} onToggle={(e) => { setOpened(e.currentTarget.open) }}>
      <summary>Conditions</summary>
      <div className="homes-create">
        <Field label="Whose coordinator">
          <select aria-label={`Whose coordinator in ${h}`} disabled={locked} value={c.whose} onChange={(e) => { set({ whose: e.target.value === "any" ? "any" : "owner" }) }}>
            <option value="owner">{ownerNow(ownerName)}</option>
            <option value="any">{ANY_OWNER}</option>
          </select>
        </Field>
        <label className="homes-create__check">
          <input type="checkbox" aria-label={`Sandboxed agents only in ${h}`} disabled={locked} checked={c.sandboxed} onChange={(e) => { set({ sandboxed: e.target.checked }) }} />{SANDBOXED}
        </label>
        <Field label="Repo (pattern on the git remote, optional)">
          <input type="text" title={REPO_NOTE} maxLength={FOLLOW_REPO_MAX} aria-label={`Repo pattern for ${h}`} disabled={locked} placeholder="github.com/acme/*" value={c.repo} onChange={(e) => { set({ repo: e.target.value }) }} />
        </Field>
        <Field label="Hosts (names, optional: all)">
          <input type="text" aria-label={`Hosts for ${h}`} disabled={locked} placeholder="all hosts" value={c.hosts} onChange={(e) => { set({ hosts: e.target.value }) }} />
        </Field>
      </div>
    </details>
  )
}

/** Whether there is something to sign: "This home's coordinator" is picked (a change, a changed condition or a
 * renewal), this browser's stored follow is to be ended, or an agent of the person's there still states that it
 * follows (a follow signed in another browser can only be ended that way). */
export const offersSave = (c: FollowChoice, saved: SavedFollow | undefined, followed: boolean): boolean =>
  c.on || saved?.on === true || followed

/** Whether an agent of the person's own in `home` states that it follows its coordinator now. */
export const followsIn = (agents: readonly MyAgent[] | null | undefined, home: string): boolean =>
  (agents ?? []).some((a) => a.home === home && a.follows === true)

/** Until when a follow saved now holds at most. */
function LongestTerm({ unsigned, now }: { unsigned: boolean; now: number }) {
  return <span className="homes-setting__now">{unsigned ? "until" : "signed, until"} {new Date((now + TERM_MAX) * 1000).toISOString().slice(0, 10)} at most</span>
}

/** "Accept tasks from" of another person's home, in one row with what stands beside it, the conditions below.
 * While a save runs, the fresh login's pop-up included, the fields are locked (#1812): the choice was taken at
 * the click, and what is signed is what stands there. */
function FollowForm({ to, ownerName, saved, now, followed, noRight }: {
  to: FollowTo; ownerName: string; saved: SavedFollow | undefined; now: number; followed: boolean
  /** The home's settings may not be saved now (#1812): the record could not be written there. Only setting
   * the follow is kept off; its end is not disabled, but the bus refuses it too until an agent of hers runs
   * there. */
  noRight?: boolean
}) {
  const home = to.home
  const start = (s: SavedFollow | undefined): FollowChoice => s === undefined || isOlder(s, to.lost) ? FOLLOW_DEFAULT : s
  const [c, setC] = useState<FollowChoice>(start(saved))
  const older = isOlder(saved, to.lost), [was, setWas] = useState(older)
  if (older !== was) { setWas(older); if (older) setC(FOLLOW_DEFAULT) } // the form stood open while that became known
  const set = (patch: Partial<FollowChoice>): void => { setC((was) => ({ ...was, ...patch })) }
  const { state, note, busy, save: send, ready, unsigned, why } = useFollowSave(to)
  const off = noRight === true && c.on // an end is not disabled (#1812); the bus may still refuse it
  const problem = followProblem(c, home.owner_anchor)
  const h = home.name
  const held = !ready || problem !== null || busy
  const save = async (): Promise<void> => {
    if (problem === null && !await send(c)) setC(start(loadFollows(to.anchor)[home.name]))
  }
  const offers = offersSave(c, older ? undefined : saved, followed)
  const label = saveLabel(c, unsigned)
  return (
    <>
      <div className="homes-setting">
        <span className="homes-setting__now">{FOLLOW_LABEL}</span>
        <div className="homes-field">
          <select aria-label={`Accept tasks from in ${h}`} disabled={busy} value={c.on ? "on" : "off"} onChange={(e) => { set({ on: e.target.value === "on" }) }}>
            <option value="off">Off</option>
            <option value="on">{"This home's coordinator"}</option>
          </select>
          {c.on && <LongestTerm unsigned={unsigned} now={now} />}
          {offers && (
            <button type="button" className="homes-primary" {...gated(off, held)}
              aria-label={`${label} for ${h}`}
              onClick={() => { void save() }}>{label}</button>
          )}
        </div>
      </div>
      {c.on && <Conditions h={h} c={c} set={set} ownerName={ownerName} locked={busy} />}
      <FollowLines problem={problem} why={offers ? why : null} state={state} note={note} />
    </>
  )
}

/** What stands below the follow's form: what keeps it from being saved, what the sending said, and why no
 * fresh login came (with the plain one where the pop-up was blocked). */
function FollowLines({ problem, why, state, note }: { problem: string | null; why?: string | null; state: string | null; note: Note | null }) {
  return (
    <>
      {problem !== null && <p className="homes-note homes-follow__line" role="alert">{problem}</p>}
      {why && <p className="homes-note homes-follow__line" role="alert">{why}</p>}
      {state && <p className="homes-note homes-follow__line" role="status">{state}</p>}
      {note && <p className="homes-note homes-follow__line" role="status">{note.text}{note.login !== null && <> <a href={note.login}>Sign in again</a></>}</p>}
    </>
  )
}

/** "Homes of other people" on the Manage page (#927, ADR-030 point 3, RT-6.54): the homes the person belongs
 * to without owning them, read-only (name, owner, state), and for each whether their own agents there follow
 * its crown. The switch and its conditions make a `follow` record, signed by the person's passkey and sent to
 * the home's trust subject under their own login; without `api` and `me` (or an anchor) the rows are the list only. */
/** What the person's own agents in a home state in their presence (RT-6.54 step 8), as the login
 * service's list of her agents gives it: of those whose presence is known, how many say their
 * host holds her pinned key and how many follow the home's crown now. Null where no agent of
 * hers in the home states anything (none signed in, or an older login service). Their own word,
 * for her only: a label, never a proof. */
export function agentsText(agents: readonly MyAgent[] | null | undefined, home: string): string | null {
  const known = (agents ?? []).filter((a) => a.home === home && a.pinned !== undefined && a.follows !== undefined)
  if (known.length === 0) return null
  const n = known.length
  const of = (k: number): string => `${k} of ${n}`
  return `Your agents here now: ${of(known.filter((a) => a.pinned).length)} on a host with your key pinned, `
    + `${of(known.filter((a) => a.follows).length)} accepting its coordinator's tasks.`
}

export function OtherHomes({ member, names, api, me, now = Date.now(), agents, open, onAddAgent, noRight, noAgent, approvals, keys = "unread", view, reads, onKeys, onMe, lost }: {
  member: MemberHome[]; names: Record<string, string>; api?: ConsoleApi; me?: Operator; now?: number
  /** Her own agents signed in now (`GET /v1/my-agents`), for each home's count. */
  agents?: readonly MyAgent[] | null
  /** The home whose form is open from the start (RT-6.54 step 9: "Yes, and accept tasks from <owner> here"). */
  open?: string
  /** Opens the "Add an agent" drawer with this home (RT-6.50 step 11). */
  onAddAgent?: (home: string) => void
  /** Names the homes whose settings may not be saved now (#1812): their follow's Save stays off. */
  noRight?: (home: string) => boolean | undefined
  /** Names the homes where the page knows that no agent of hers runs (#1812): an open active one says so. */
  noAgent?: (home: string) => boolean
  /** A live row's signed approvals. */
  approvals?: (home: string) => MemberParts
  /** What the key list says of the person: what a follow without a signature counts for now (RT-6.64). */
  keys?: KeyState
  /** That list, null while it is not read. */
  view?: KeysView | null
  /** The person's own records are being read. */
  reads?: boolean
  /** Takes a key list that says something else than `keys` did. */
  onKeys?: (view: KeysView) => void
  /** Takes the login read again after a fresh one (#1812). */
  onMe?: (me: Operator) => void
  /** The homes whose newest follow is by a passkey removed since. */
  lost?: LostHomes
}) {
  // keyed by the anchor: it arrives after the first paint (`/v1/me`) and again on a reconnect, and rows read
  // before it would show "requests only" with the switch off, one click from signing an end by mistake
  return <OtherHomesOf key={me?.anchor ?? ""} member={member} names={names} api={api} me={me} now={now} agents={agents} first={open} onAddAgent={onAddAgent} noRight={noRight} noAgent={noAgent} approvals={approvals} keys={keys} view={view} reads={reads} onKeys={onKeys} onMe={onMe} lost={lost} />
}

/** The row's "Add agent": none for a retired home or where the page cannot open the drawer. */
function AddHere({ home, onAddAgent }: { home: MemberHome; onAddAgent?: (home: string) => void }) {
  if (!onAddAgent || home.state === "retired") return null
  return <RowButton tip="Add agent" label={`Add agent to ${home.name}`} onClick={() => { onAddAgent(home.name) }}><BotIcon /></RowButton>
}

const NO_PARTS: MemberParts = { cell: <div className="home-row__cell" />, select: null, edit: () => {} }

/** What the page puts into a row beside the follow: nothing for a retired home, where no agent runs any more. */
function liveParts(home: MemberHome, approvals?: (home: string) => MemberParts): MemberParts {
  return (home.state === "retired" ? undefined : approvals?.(home.name)) ?? NO_PARTS
}

/** The row's first column: the home and its owner. */
function MemberName({ m, owner }: { m: MemberHome; owner: string }) {
  return (
    <div className="home-row__id">
      <span className="home__name">{m.name}</span>
      <span className="home-row__sub">
        <span>Owner {owner}</span>
        {m.state !== "active" && <Chip kind="idle">{m.state}</Chip>}
      </span>
    </div>
  )
}

/** The row's "Tasks from", with what the person's own agents there state as its tooltip; empty where nothing can
 * be signed, so nothing is known. */
function FollowCell({ look, stated, home, onSign }: { look: FollowLook | null; stated: string | null; home: string; onSign: () => void }) {
  if (look === null) return <div className="home-row__cell home-row__tasks" />
  return (
    <div className="home-row__cell home-row__tasks" title={stated ?? undefined}>
      <span className="home-row__label">Tasks from</span>
      <span className={`home-row__value${look.value === "Coordinator" ? "" : " home-row__value--default"}`}>{look.value}</span>
      {look.to && <span className="home-row__value home-row__value--own"><span className="foreign-arrow">→</span>{look.to}</span>}
      {look.until && <span className="home-row__note">until {look.until}</span>}
      {look.why && <span className="homes-mandate homes-mandate--expired">{look.why}</span>}
      <NotSigned mark={look.mark ?? null} />
      {look.removed && <button type="button" aria-label={`Sign: ${FOLLOW_LABEL} in ${home}`} onClick={onSign}>Sign</button>}
    </div>
  )
}

/** What a row needs to sign a follow: a login's anchor and the console's API. */
interface RowFollow extends Omit<FollowTo, "home"> { saved: SavedFollow | undefined }

const lookOf = ({ saved, keys, lost }: RowFollow, m: MemberHome, now: number): FollowLook =>
  removedLook(unsignedLook(followLook(saved, m.owner_anchor, now), saved, keys), saved, lost)

/** What "Edit" opens under a row: the home's signed approvals and the follow form. */
function MemberSettings({ m, owner, follow, select, now, followed, noRight, noAgent, onAddAgent }: {
  m: MemberHome; owner: string; follow: RowFollow; select: ReactNode; now: number; followed: boolean
  noRight?: boolean
  /** No agent of hers runs in the home (#1812): the note above the first field, with "Add agent". */
  noAgent?: boolean; onAddAgent?: (home: string) => void
}) {
  return (
    <div className="home-row__edit">
      <section className="homes-section" aria-label={`Coordination Settings of ${m.name}`}>
        <h3 className="homes-add__title">Coordination Settings</h3>
        {noAgent === true && <NoAgentHere home={m.name} onAddAgent={onAddAgent} />}
        <div className="homes-coord">
          {select}
          <FollowForm to={{ ...follow, home: m }} ownerName={owner} saved={follow.saved} now={now} followed={followed} noRight={noRight} />
        </div>
      </section>
    </div>
  )
}

/** A home of another person in the grid of the own ones: no chat mirror to show. `follow` is
 * null where nothing can be signed: an empty "Tasks from", no "Edit". */
function MemberRow({ m, owner, stated, followed, follow, now, open, onToggle, onAddAgent, noRight, noAgent, parts }: {
  m: MemberHome; owner: string; stated: string | null; follow: RowFollow | null; now: number
  open: boolean; onToggle: () => void; onAddAgent?: (home: string) => void;
  /** The home's settings may not be saved now (#1812): its follow's Save stays off. */
  noRight?: boolean; parts: MemberParts; followed: boolean
  /** No agent of hers runs in this active home (#1812): the open row says so, with "Add agent" beside it. */
  noAgent?: boolean
}) {
  const shown = open && follow !== null
  const says = shown && noAgent === true // the note holds "Add agent": the row's own is left out
  return (
    <li className={`home-row${shown ? " home-row--open" : ""}`} aria-label={`Home ${m.name} of ${owner}`}>
      <div className="home-row__main" data-cols="">
        <MemberName m={m} owner={owner} />
        <div className="home-row__cell" />
        {parts.cell}
        <FollowCell look={follow && lookOf(follow, m, now)} stated={stated} home={m.name} onSign={() => { if (!open) onToggle() }} />
        <div className="home-row__acts">
          {!says && <AddHere home={m} onAddAgent={onAddAgent} />}
          {follow && <RowButton tip="Edit" label={`Edit ${m.name}`} aria-expanded={open} onClick={onToggle}><PencilIcon /></RowButton>}
        </div>
      </div>
      {shown && <MemberSettings m={m} owner={owner} follow={follow} select={parts.select} now={now} followed={followed} noRight={noRight}
        noAgent={says} onAddAgent={onAddAgent} />}
    </li>
  )
}

/** "Leave it": keeps that the notice was put away for the home's new owner; what changed, by home. */
function leftFollow(anchor: string, m: MemberHome, was: SavedFollow | undefined): Record<string, SavedFollow> {
  if (was === undefined || m.owner_anchor === undefined) return {}
  const s = { ...was, left: m.owner_anchor }
  saveFollow(anchor, m.name, s)
  return { [m.name]: s }
}

/** The notice that a followed home has another owner now: follow the new one, or leave it. */
function EndedNotice({ home, owner, onFollow, onLeave }: { home: string; owner: string; onFollow: () => void; onLeave: () => void }) {
  return (
    <div className="notice" role="alert" aria-label={`New owner: ${home}`}>
      <span>{home} has a new owner. Your agents no longer accept its coordinator's tasks.</span>
      <button type="button" aria-label={`Accept from ${owner} in ${home}`} onClick={onFollow}>Accept from {owner}</button>
      <button type="button" aria-label={`Leave ${home} as it is`} onClick={onLeave}>Leave it</button>
    </div>
  )
}

/** What this browser sent, home by home, read again after each follow that is kept, here or in another tab. */
export function useFollows(anchor: string) {
  const [saved, setSaved] = useState<Record<string, SavedFollow>>(() => anchor === "" ? {} : loadFollows(anchor))
  useEffect(() => anchor === "" ? undefined : onFollows(() => { setSaved((was) => ({ ...was, ...loadFollows(anchor) })) }), [anchor])
  return [saved, setSaved] as const
}

/** The notices of the follows that ended, above the list of homes. */
function EndedNotices({ ended, names, show, leave }: {
  ended: MemberHome[]; names: Record<string, string>
  show: (m: MemberHome, name: string | null) => void; leave: (m: MemberHome) => void
}) {
  return (
    <>
      {ended.map((m) => (
        <EndedNotice key={m.name} home={m.name} owner={names[m.owner] ?? "the new owner"}
          onFollow={() => { show(m, m.name) }} onLeave={() => { leave(m) }} />
      ))}
    </>
  )
}

function OtherHomesOf({ member, names, api, me, now, agents, first, onAddAgent, noRight, noAgent, approvals, keys, view, reads, onKeys, onMe, lost }: {
  member: MemberHome[]; names: Record<string, string>; api?: ConsoleApi; me?: Operator; now: number
  agents?: readonly MyAgent[] | null; first?: string; onAddAgent?: (home: string) => void
  noRight?: (home: string) => boolean | undefined; noAgent?: (home: string) => boolean
  approvals?: (home: string) => MemberParts; keys: KeyState; view?: KeysView | null; reads?: boolean; onKeys?: (view: KeysView) => void
  onMe?: (me: Operator) => void; lost?: LostHomes
}) {
  const anchor = me?.anchor ?? ""
  const [open, setOpen] = useState<string | null>(first ?? null)
  const [saved, setSaved] = useFollows(anchor)
  if (member.length === 0) return null
  const can = api !== undefined && anchor !== ""
  const sec = Math.floor(now / 1000)
  const ended = can ? member.filter((m) => followEnded(saved[m.name], m.owner_anchor, sec)) : []
  const show = (m: MemberHome, name: string | null): void => {
    setOpen(name)
    liveParts(m, approvals)?.edit(name)
  }
  const leave = (m: MemberHome): void => {
    const s = leftFollow(anchor, m, saved[m.name])
    setSaved((all) => ({ ...all, ...s }))
  }
  return (
    <section className="homes-card" aria-label="Homes of other people">
      <div className="homes-card__head">
        <div className="homes-card__title"><h2>Homes of other people</h2></div>
      </div>
      <EndedNotices ended={ended} names={names} show={show} leave={leave} />
      <ul className="homes-list">
        {member.map((m) => (
          <MemberRow key={m.name} m={m} owner={names[m.owner] ?? "unknown"} stated={can ? agentsText(agents, m.name) : null} followed={followsIn(agents, m.name)}
            now={sec} open={open === m.name} onToggle={() => { show(m, open === m.name ? null : m.name) }}
            onAddAgent={onAddAgent} noRight={noRight?.(m.name)} noAgent={m.state === "active" && noAgent?.(m.name) === true} parts={liveParts(m, approvals)}
            follow={can ? { api, anchor, keys, view, reads, onKeys, ...(me ? { fresh: { me, onMe } } : {}), saved: saved[m.name], lost: lost?.get(m.name), onSaved: (s) => { setSaved((was) => ({ ...was, [m.name]: s })) } } : null} />
        ))}
      </ul>
    </section>
  )
}
