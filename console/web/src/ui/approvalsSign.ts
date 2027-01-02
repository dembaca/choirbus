import { alone } from "../trust/alone"
import { TrustRefused, type ConsoleApi, type HomesAnswer, type MyAgent } from "../api/types"
import { APPROVALS_TERM, lacking, loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { chatApprovalsEnvelope } from "../trust/build"
import { loadRetired, noteRetired } from "../trust/retiredStore"
import { NoAnswer, within } from "../trust/limit"
import { b64u, LIFE } from "../trust/signedobj"
import { pause, RATE_TRIES, type Waiting } from "./rateWait"
import { stillListed } from "./stillListed"
import { failureText, sender } from "./TrustParts"

/** Where one record goes (point 10: once per home). `required`: an agent of theirs runs there, by the login
 * service's list, or the login may write the home without one (`waits`, #1902: the record waits there for an
 * agent), or nothing says that it may not (`useMyAgents.mayTake`); `other`: the further homes they own or belong to, where the login service refuses the publish (a
 * halted home, one beyond its bound, any home without an agent with a login service before 0.134.0). `unchecked`:
 * no list of their agents says where one runs. */
export interface Targets { required: string[]; other: string[]; gone?: Gone; unchecked?: boolean }

export function targetsOf(homes: string[], mine: readonly MyAgent[] | null, waits: readonly string[] = []): Targets {
  const required = [...new Set([...(mine ?? []).map((a) => a.home), ...waits])].filter((h) => homes.includes(h))
  return { required, other: homes.filter((h) => !required.includes(h)) }
}

/** The homes the person owns or belongs to, never a retired one. */
export function approvalHomes(data: HomesAnswer): string[] {
  const live = [...data.owned.filter((h) => !h.retired), ...(data.member ?? []).filter((h) => h.state !== "retired")]
  return [...new Set(live.map((h) => h.name))]
}

/** A home no record goes to and none is missed from (RT-6.52 step 1b, #1797). */
export type Gone = (home: string) => boolean

const noneGone: Gone = () => false

/** What one answer of `GET /v1/homes` says about each home it lists; a home both ways counts as retired. */
function statesOf(data: HomesAnswer | null): { retired: Set<string>; live: Set<string> } {
  const rows = data === null ? [] : [
    ...[...data.owned, ...data.offered].map((h) => ({ name: h.name, retired: Boolean(h.retired) })),
    ...(data.member ?? []).map((h) => ({ name: h.name, retired: h.state === "retired" })),
  ]
  const names = (retired: boolean) => new Set(rows.filter((h) => h.retired === retired).map((h) => h.name))
  return { retired: new Set([...names(true), ...(data?.retired_names ?? [])]), live: names(false) }
}

/** The answers already written down, each with the anchor. Once per answer: two tabs that read at different times
 * would else undo each other's mark at every render. */
const noted = new WeakMap<HomesAnswer, string>()

/** Gone: a home the answer lists as retired or names in `retired_names`, and one this browser has seen listed so (`retiredStore.ts`) that the
 * answer does not list as active again. A home that is merely in no list is not gone. */
export function goneHomes(data: HomesAnswer | null, anchor: string): Gone {
  const { retired, live } = statesOf(data)
  if (data !== null && noted.get(data) !== anchor) {
    noteRetired(anchor, { retired, live })
    noted.set(data, anchor)
  }
  const seen = new Set(loadRetired(anchor))
  return (home) => retired.has(home) || (seen.has(home) && !live.has(home))
}

/** Where the next record of either kind goes. `waits`: the homes without an agent that the login may write. */
export function targetsFor(data: HomesAnswer | null, mine: readonly MyAgent[] | null | undefined, anchor: string, waits: readonly string[] = []): Targets {
  return { ...targetsOf(data === null ? [] : approvalHomes(data), mine ?? null, waits), gone: goneHomes(data, anchor) }
}

/** The record's targets, then every other home that still runs an earlier one and is not gone. */
export function homesFor(targets: Targets, old: Delivery["old"]): string[] {
  const behind = Object.keys(old).filter((home) => !targets.gone?.(home))
  return [...new Set([...targets.required, ...targets.other, ...behind])]
}

/** The homes that lack the record and are not gone. */
export function stillLacking(s: Parameters<typeof lacking>[0], now: number, gone: Gone = noneGone): string[] {
  return lacking(s, now).filter((home) => !gone(home))
}

export type SignResult = Sent<SavedApprovals>

/** What "Send again" says beside its button (RT-6.52 step 1b). */
export const SENT = "Sent."
export const ALREADY = "Already there."
export const STOPPED = "Changed meanwhile: sending stopped."
export const TOO_OLD = "Too old to send again. Renew it."
export const NONE_KEPT = "Nothing was sent: this browser keeps no current setting."

export const NOWHERE = "Nothing was sent: no agent of yours runs in any of your homes."

/** One send: null where the home took it, else what refused it. */
async function refusalOf(send: ReturnType<typeof sender>, home: string, raw: Uint8Array) {
  try { await send(home, raw); return null } catch (e: unknown) {
    const state = e instanceof TrustRefused ? e.state : e instanceof NoAnswer ? "no-answer" : ""
    return { state, why: failureText(e), login: state === "login_stale" ? (e as TrustRefused).login : null }
  }
}

/** What a sent record keeps of its delivery: `chat-approvals` and `foreign-requests` alike. */
export interface Delivery { envelope: string; iat: number; until: number; exp: number; took: string[]; failed: string[]; old: Record<string, number> }

/** How the round ended where it ended early (#1910): `no-answer` and `rate` leave the record's fate open, so a
 * caller tells them apart from a plain refusal by this field, never by the sentence in `problem`. */
export type RoundEnd = "rate" | "no-answer" | "login_stale"

/** `passed`: the homes that refused and are no failure (`count`), left out where there is none. `said`: what "Send again"
 * says where nothing failed. */
export interface Sent<R> { saved: R | null; problem: string | null; login: string | null; end?: RoundEnd | null; passed?: string[]; said?: string }

/** A refusal that is no failure. It names the `refused` homes, which the line listed until now, once one of them leaves
 * the list (`listed`), and says why only where a list of their agents tells (`unchecked`). */
function refusal(refused: readonly string[], listed: readonly string[], unchecked = false): string {
  const who = refused.every((home) => listed.includes(home)) ? "Refused" : `${refused.join(", ")} refused`
  return unchecked ? `${who}.` : `${who}: no agent of yours runs there.`
}

/** A round of "Send again" with what it says: every click gets a word, also where nothing failed. `homes`: those that
 * lacked the record when the sending began. */
export function answered<R extends Delivery>(got: Sent<R>, homes: readonly string[], now: number, unchecked?: boolean): Sent<R> {
  if (got.problem !== null) return got
  if (got.saved === null) return { ...got, said: STOPPED }
  if (homes.length === 0) return { ...got, said: ALREADY }
  const refused = (got.passed ?? []).filter((home) => homes.includes(home))
  return { ...got, said: refused.length === 0 ? SENT : refusal(refused, lacking(got.saved, now), unchecked) }
}

/** One home's send, waiting at the console's own limit (429 `rate`) and only there. `left`: the round ends with
 * nothing more sent or kept, because the page was left or another record replaced the kept one meanwhile. */
async function sendWaiting(send: () => ReturnType<typeof refusalOf>, waiting: Waiting | undefined, exp: number,
  checkpoint: () => () => boolean) {
  let no = await send()
  for (let tries = 0; waiting && no?.state === "rate" && tries < RATE_TRIES; tries++) {
    const replaced = checkpoint() // kept before the wait: a tab closed during it loses nothing
    const again = await pause(waiting, exp)
    if (waiting.left.aborted || replaced()) return { no, left: true }
    if (!again) break
    await waiting.still?.() // throws: what the round has is kept since before the wait
    no = await send()
  }
  return { no, left: false }
}

/** How a round waits at the limit, and how it keeps what it has before it does. */
interface Patience<R> { waiting: Waiting; keep: (r: R) => void; latest: () => Delivery | null }

/** Who has the record and who does not, as a round goes. */
interface Tally { took: Set<string>; failed: Set<string>; passed: string[]; old: Record<string, number>; why: string | null; login: string | null;
  end: RoundEnd | null }

/** The round ends at these: an old login, a limit not waited out, a console that does not answer. */
const ENDS: ReadonlySet<string> = new Set(["login_stale", "rate", "no-answer"])

/** Notes one home's answer. True: the round ends here. A refusal from a home that is not `required` (no agent of
 * theirs, and no right of the login without one) is no failure but noted as passed over; such a home stays listed
 * only while it runs an earlier record. */
function count(t: Tally, home: string, no: Awaited<ReturnType<typeof refusalOf>>, required: string[]): boolean {
  if (no === null) {
    t.took.add(home)
    delete t.old[home]
  }
  const passedOver = no?.state === "refused" && !required.includes(home)
  if (passedOver) t.passed.push(home)
  if (no === null || passedOver) { t.failed.delete(home); return false }
  t.failed.add(home)
  t.why = no.why
  if (ENDS.has(no.state)) t.end = no.state as RoundEnd
  if (no.state === "login_stale") t.login = no.login
  return ENDS.has(no.state)
}

/** Another signature took this record's place in the browser's storage. None kept is no replacement (a browser
 * that refuses storage), nor is an older one (a write that failed left it there). */
const replaces = (kept: Delivery | null, record: Delivery): boolean =>
  kept !== null && kept.envelope !== record.envelope && kept.iat >= record.iat

/** Sends `record` to `homes` and notes, home by home, who has it and who does not. Where the round ends early, every
 * home not reached yet lacks the record too. null: the round was left, and what it kept before its wait stands. */
async function deliver<R extends Delivery>(api: ConsoleApi, record: R, to: { homes: string[]; required: string[] },
  patience?: Patience<R>) {
  const send = sender(api)
  const raw = new TextEncoder().encode(record.envelope)
  const t: Tally = { took: new Set(record.took), failed: new Set(record.failed), passed: [], old: { ...record.old }, why: null, login: null, end: null }
  const kept = (failed = t.failed): R => ({ ...record, took: [...t.took], failed: [...failed], old: t.old })
  const checkpoint = (rest: string[]) => (): (() => boolean) => {
    const sofar = new Set(t.failed)
    addMissed(sofar, rest, t.took)
    patience?.keep(kept(sofar))
    return () => replaces(patience?.latest() ?? null, record)
  }
  for (const [i, home] of to.homes.entries()) {
    const { no, left } = await sendWaiting(
      () => refusalOf(send, home, raw), patience?.waiting, record.exp, checkpoint(to.homes.slice(i)))
    if (left) return null
    if (count(t, home, no, to.required)) {
      addMissed(t.failed, to.homes.slice(i + 1), t.took)
      break
    }
  }
  return { record: kept(), problem: t.why, login: t.login, end: t.end, passed: t.passed }
}

function addMissed(failed: Set<string>, rest: string[], took: Set<string>): void {
  for (const home of rest) if (!took.has(home)) failed.add(home)
}

/** A record no home has, none lacks and none failed for is not worth keeping. */
const worthKeeping = (r: Delivery): boolean => r.took.length + r.failed.length + Object.keys(r.old).length > 0

export async function sendRecord<R extends Delivery>(i: {
  api: ConsoleApi; record: R; homes: string[]; required: string[]; keep: (r: R) => void
  /** Wait at the console's limit (the Manage page); `latest` is the record kept now. */
  patient?: { waiting: Waiting; latest: () => Delivery | null }
}): Promise<Sent<R>> {
  const patience = i.patient && { ...i.patient, keep: i.keep }
  const got = await deliver(i.api, i.record, i, patience)
  if (got === null) return { saved: null, problem: null, login: null, end: null }
  const { record, problem, login, end, passed } = got
  if (!worthKeeping(record)) return { saved: null, problem: NOWHERE, login, end }
  i.keep(record)
  return { saved: record, problem, login, end, ...(passed.length > 0 ? { passed } : {}) }
}

const keepApprovals = (anchor: string) => (r: SavedApprovals): void => { saveApprovals(anchor, r) }

const patientApprovals = (anchor: string, waiting: Waiting | undefined) =>
  waiting && { waiting, latest: () => loadApprovals(anchor) }

/** What the homes hold of the records before the next one: each home that took the last one runs it until it ends. */
export function held(last: Delivery | null, now: number): Record<string, number> {
  const old = { ...(last?.old ?? {}) }
  for (const home of last?.took ?? []) old[home] = Math.max(old[home] ?? 0, last?.until ?? 0)
  return Object.fromEntries(Object.entries(old).filter(([, until]) => until > now))
}

/** Signs one record with one gesture, sends it to every target and keeps it in this browser. */
export async function signApprovals(i: {
  api: ConsoleApi; anchor: string; signerKey: string; rp: string; now: number; targets: Targets
  level: SavedApprovals["default"]; homes: SavedApprovals["homes"]; last: SavedApprovals | null
  /** The highest number the agents state (`statedNumber`): a record signed elsewhere, by a fast clock too. */
  stated?: number
  waiting?: Waiting
  /** Between the gesture and the sending: throws where nothing may go out or be kept any more. */
  check?: () => void
}): Promise<SignResult> {
  // a running number: a host takes only a newer one, so it never repeats or goes back in this browser
  const iat = Math.max(i.now, (i.last?.iat ?? 0) + 1, (i.stated ?? 0) + 1)
  const until = iat + APPROVALS_TERM
  // no await before this call: the browser asks for the passkey only right after a click
  const raw = await chatApprovalsEnvelope({
    signer: i.anchor, signerKey: i.signerKey, default: i.level, homes: i.homes, now: iat, until, rp: i.rp,
  })
  return alone(i.anchor, async () => {
    await stillListed(i.api, i.signerKey)
    i.check?.()
    const record: SavedApprovals = {
      default: i.level, homes: i.homes, until, iat, envelope: new TextDecoder().decode(raw),
      exp: iat + LIFE["chat-approvals"], took: [], old: held(i.last, i.now), failed: [],
    }
    const homes = homesFor(i.targets, record.old)
    return sendRecord({
      api: i.api, record, homes, required: i.targets.required, keep: keepApprovals(i.anchor),
      patient: patientApprovals(i.anchor, i.waiting),
    })
  })
}

/** How long "Send again" waits for the bus's word of who has the record already. */
export const HOLDERS_MS = 5_000

/** The homes whose subject holds this very record, as the bus says now (RT-6.52 step 10d): a subject keeps 32 records
 * of all kinds, so one a home has is not sent there once more (#1902). None where that cannot be read (an older login
 * service, a reading not complete, no answer in time), so a send is never held back by it. */
export async function holdersOf(api: ConsoleApi, envelope: string): Promise<string[]> {
  try {
    const own = await within(HOLDERS_MS, api.trustOwn())
    if (own?.state !== "complete") return []
    const text = b64u(new TextEncoder().encode(envelope))
    return [...new Set(own.records.filter((r) => r.envelope === text).map((r) => r.home))]
  } catch { return [] }
}

/** `record` with the homes that `have` it noted as such: none of them lacks it any more. */
export function settled<R extends Delivery>(record: R, have: readonly string[]): R {
  if (have.length === 0) return record
  const old = Object.fromEntries(Object.entries(record.old).filter(([home]) => !have.includes(home)))
  return { ...record, took: [...new Set([...record.took, ...have])], failed: record.failed.filter((h) => !have.includes(h)), old }
}

/** Sends the record signed last, as it is, to the homes that lack it: no new gesture. A home that holds it already
 * is skipped. `check`: once the bus said who holds it, before anything is sent or kept; throws where nothing may go
 * out any more. */
export async function sendAgain(i: {
  api: ConsoleApi; anchor: string; last: SavedApprovals; now: number; targets: Targets; waiting?: Waiting; check?: () => void
}): Promise<SignResult> {
  // asked first, so nothing waits after the check
  const last = settled(i.last, await holdersOf(i.api, i.last.envelope))
  i.check?.()
  const homes = stillLacking(last, i.now, i.targets.gone)
  return answered(await sendRecord({
    api: i.api, record: last, homes, required: i.targets.required, keep: keepApprovals(i.anchor),
    patient: patientApprovals(i.anchor, i.waiting),
  }), homes, i.now, i.targets.unchecked)
}
