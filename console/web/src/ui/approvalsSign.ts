import { TrustRefused, type ConsoleApi, type HomesAnswer, type MyAgent } from "../api/types"
import { APPROVALS_TERM, lacking, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { chatApprovalsEnvelope } from "../trust/build"
import { LIFE } from "../trust/signedobj"
import { failureText, sender } from "./TrustParts"

/** Where one record goes (point 10: once per home of the person's agents). `required`: an agent of theirs
 * runs there, by the login service's list; `other`: the further homes they own or belong to, where the
 * login service refuses the publish if no agent of theirs runs. */
export interface Targets { required: string[]; other: string[] }

export function targetsOf(homes: string[], mine: readonly MyAgent[] | null): Targets {
  const required = [...new Set((mine ?? []).map((a) => a.home))].filter((h) => homes.includes(h))
  return { required, other: homes.filter((h) => !required.includes(h)) }
}

/** The homes the person owns or belongs to, never a retired one. */
export function approvalHomes(data: HomesAnswer): string[] {
  const live = [...data.owned.filter((h) => !h.retired), ...(data.member ?? []).filter((h) => h.state !== "retired")]
  return [...new Set(live.map((h) => h.name))]
}

export type SignResult = Sent<SavedApprovals>

const NOWHERE = "Nothing was sent: no agent of yours runs in any of your homes."

/** One send: null where the home took it, else what refused it. */
async function refusalOf(send: ReturnType<typeof sender>, home: string, raw: Uint8Array) {
  try { await send(home, raw); return null } catch (e: unknown) {
    const state = e instanceof TrustRefused ? e.state : ""
    return { state, why: failureText(e), login: state === "login_stale" ? (e as TrustRefused).login : null }
  }
}

/** What a sent record keeps of its delivery: `chat-approvals` and `foreign-requests` alike. */
export interface Delivery { envelope: string; until: number; took: string[]; failed: string[]; old: Record<string, number> }

export interface Sent<R> { saved: R | null; problem: string | null; login: string | null }

/** Sends `record` to `homes` and notes, home by home, who has it and who does not. A refusal from a home
 * without an agent of theirs is no failure; such a home stays listed only while it runs an earlier record. An
 * old login ends the round: every home not reached yet lacks the record too. */
async function deliver<R extends Delivery>(api: ConsoleApi, record: R, homes: string[], required: string[]) {
  const send = sender(api)
  const raw = new TextEncoder().encode(record.envelope)
  const took = new Set(record.took), failed = new Set(record.failed), old = { ...record.old }
  let why: string | null = null, login: string | null = null
  for (const [i, home] of homes.entries()) {
    const no = await refusalOf(send, home, raw)
    if (no === null) {
      took.add(home)
      delete old[home]
    }
    const passedOver = no?.state === "refused" && !required.includes(home)
    if (no === null || passedOver) { failed.delete(home); continue }
    failed.add(home)
    why = no.why
    if (no.state === "login_stale") {
      login = no.login
      addMissed(failed, homes.slice(i + 1), took)
      break
    }
  }
  return { record: { ...record, took: [...took], failed: [...failed], old }, problem: why, login }
}

function addMissed(failed: Set<string>, rest: string[], took: Set<string>): void {
  for (const home of rest) if (!took.has(home)) failed.add(home)
}

/** A record no home has, none lacks and none failed for is not worth keeping. */
const worthKeeping = (r: Delivery): boolean => r.took.length + r.failed.length + Object.keys(r.old).length > 0

export async function sendRecord<R extends Delivery>(i: {
  api: ConsoleApi; record: R; homes: string[]; required: string[]; keep: (r: R) => void
}): Promise<Sent<R>> {
  const { record, problem, login } = await deliver(i.api, i.record, i.homes, i.required)
  if (!worthKeeping(record)) return { saved: null, problem: NOWHERE, login }
  i.keep(record)
  return { saved: record, problem, login }
}

const keepApprovals = (anchor: string) => (r: SavedApprovals): void => { saveApprovals(anchor, r) }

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
}): Promise<SignResult> {
  // a running number: a host takes only a newer one, so it never repeats or goes back in this browser
  const iat = Math.max(i.now, (i.last?.iat ?? 0) + 1, (i.stated ?? 0) + 1)
  const until = iat + APPROVALS_TERM
  // no await before this call: the browser asks for the passkey only right after a click
  const raw = await chatApprovalsEnvelope({
    signer: i.anchor, signerKey: i.signerKey, default: i.level, homes: i.homes, now: iat, until, rp: i.rp,
  })
  const record: SavedApprovals = {
    default: i.level, homes: i.homes, until, iat, envelope: new TextDecoder().decode(raw),
    exp: iat + LIFE["chat-approvals"], took: [], old: held(i.last, i.now), failed: [],
  }
  const homes = [...new Set([...i.targets.required, ...i.targets.other, ...Object.keys(record.old)])]
  return sendRecord({ api: i.api, record, homes, required: i.targets.required, keep: keepApprovals(i.anchor) })
}

/** Sends the record signed last, as it is, to the homes that lack it: no new gesture. */
export function sendAgain(i: {
  api: ConsoleApi; anchor: string; last: SavedApprovals; now: number; targets: Targets
}): Promise<SignResult> {
  return sendRecord({
    api: i.api, record: i.last, homes: lacking(i.last, i.now), required: i.targets.required, keep: keepApprovals(i.anchor),
  })
}
