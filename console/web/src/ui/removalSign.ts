// Reading what a passkey signed, and signing it once more with another one before the first is removed (#1768,
// RT-6.55 step 5): every gesture first, the removal last, since a removed key never comes back.
import { TrustRefused, type ConsoleApi, type HomesAnswer, type KeysView, type MyAgent, type PersonKey } from "../api/types"
import { loadApprovals, saveApprovals } from "../trust/approvalsStore"
import { signedAgain } from "../trust/build"
import { saveFollow } from "../trust/followStore"
import { loadForeign, saveForeign } from "../trust/foreignStore"
import type { ApprovalsRecord, FollowRecord, PatternRecord, RequestsRecord } from "../trust/ownSettings"
import { savePattern } from "../trust/patternStore"
import { LIFE, unb64u, type Bytes } from "../trust/signedobj"
import { held, homesFor, sendRecord, targetsFor, type Delivery, type Targets } from "./approvalsSign"
import { approvalsCopy, followCopy, requestsCopy } from "./ownRead"
import { keptNumber, leftWithout, planRemoval, type Again, type RemovalPlan } from "./removal"
import { StaleLogin, type SignItem } from "./signRun"
import { CHANGED_TEXT } from "./standing"
import { followSignerOf } from "./TrustFollow"
import { loadKey, nowSec, sender } from "./TrustParts"

/** Beside a row whose setting could not be read again after its gesture. */
const UNREAD_TEXT = "Your settings could not be read"

/** What the dialog knows. `gone`: the key is off the list already. */
export type Reading =
  | { state: "reading" | "unread" | "gone" }
  | { state: "read"; plan: RemovalPlan; keys: KeysView; data: HomesAnswer; mine: MyAgent[] | null }

type Judged = Extract<Reading, { state: "read" }>
type Around = Pick<Judged, "data" | "mine">

/** Reads the person's own records, keys, homes and agents (`around`: the last two as read before). Whatever fails,
 * "could not be read", never "nothing ends". */
export async function readRemoval(api: ConsoleApi, anchor: string, key: PersonKey, around?: Around): Promise<Reading> {
  try {
    const [own, keys, data, mine] = await Promise.all([
      api.trustOwn(), api.keysList(), around ? around.data : api.homes(), around ? around.mine : api.myAgents()])
    if (!isListed(keys, key)) return { state: "gone" }
    if (own?.state === "reading") return { state: "reading" }
    if (own?.state !== "complete") return { state: "unread" }
    const records = own.records.map((r) => ({ home: r.home, raw: unb64u(r.envelope) }))
    return { state: "read", plan: await planRemoval({ anchor, key, keys, records, data, mine, now: nowSec() }), keys, data, mine }
  } catch { return { state: "unread" } }
}

const isListed = (keys: KeysView, key: PersonKey): boolean => keys.keys.some((k) => k.credential_id === key.credential_id)
const isWhole = (kind: Again["kind"]): boolean => kind === "chat-approvals" || kind === "foreign-requests"

/** The one other key that signs all of `signs`: with an approvals' setting among them one that counts for approvals,
 * else any. Of these the one this browser made, else the first. */
export function otherKey(keys: KeysView, anchor: string, removed: PersonKey, signs: readonly Again[], here: string): { key: PersonKey; rp: string } | null {
  const { left, able } = leftWithout(keys, removed), from = signs.some((a) => isWhole(a.kind)) ? able : left
  const { key, rp } = followSignerOf({ ...keys, keys: from }, loadKey(anchor)?.cred ?? null, here)
  const by = from.find((k) => k.credential_id === key)
  return by === undefined ? null : { key: by, rp }
}

/** Whether the key may go now, by the key list read right before: "go", it is "gone" already, or the list is not what
 * the dialog showed: `last` and `lost` as shown, `signer` the key that signed. "unread": the list cannot be read. */
export async function mayRemove(api: ConsoleApi, key: PersonKey, shown: { last: boolean; lost: boolean; signer?: PersonKey }): Promise<"go" | "gone" | "changed" | "unread"> {
  let keys: KeysView
  try { keys = await api.keysList() } catch { return "unread" }
  if (!isListed(keys, key)) return "gone"
  const { left, able } = leftWithout(keys, key)
  const less = (left.length === 0 && !shown.last) || (able.length === 0 && !shown.lost)
  return less || (shown.signer !== undefined && !isListed(keys, shown.signer)) ? "changed" : "go"
}

/** `key`: the one that goes. */
interface By { api: ConsoleApi; anchor: string; key: PersonKey; reading: Judged; signer: PersonKey; rp: string; targets: Targets; still: () => boolean }

/** A signed envelope on its way: what one gesture gave, sent again without another one where a home lacks it. */
interface Signed { raw: Bytes; iat: number; tried?: true; sent?: Delivery }

/** Keeps the whole setting in this browser as sent, where it could show it. */
function keepWhole({ anchor }: By, { kind, record }: Again, d: Delivery): void {
  if (kind === "chat-approvals") {
    const copy = approvalsCopy(record as unknown as ApprovalsRecord, d)
    if (copy !== null) saveApprovals(anchor, copy)
    return
  }
  const copy = requestsCopy(record as unknown as RequestsRecord, d), last = loadForeign(anchor)
  // which homes the person gave a level themselves only this browser's copy of the same setting says
  const own = last !== null && (last.iat === record.iat || last.envelope === d.envelope) ? last.own : undefined
  if (copy !== null) saveForeign(anchor, { ...copy, ...(own ? { own } : {}) })
}

const lastCopy = (anchor: string, kind: Again["kind"]): Delivery | null => kind === "chat-approvals" ? loadApprovals(anchor) : loadForeign(anchor)

/** To every home of the person's, as "Sign" on the page sends it. Throws while one with an agent of theirs lacks it. */
async function sendWhole(by: By, a: Again, s: Signed): Promise<void> {
  const { targets, anchor } = by
  const runs = Object.fromEntries(a.homes.map((h) => [h, a.record.until]))
  s.sent ??= {
    envelope: new TextDecoder().decode(s.raw), iat: s.iat, until: a.record.until, exp: s.iat + LIFE[a.kind], took: [], failed: [],
    old: { ...held(lastCopy(anchor, a.kind), nowSec()), ...runs },
  }
  const { took } = s.sent
  const got = await sendRecord({
    api: by.api, record: s.sent, homes: homesFor(targets, s.sent.old).filter((h) => !took.includes(h)), required: targets.required,
    keep: (d) => { s.sent = d; keepWhole(by, a, d) },
  })
  if (got.login !== null) throw new StaleLogin()
  if (got.problem !== null) throw new Error(got.problem)
}

/** To the one home it names. A home without an agent of the person's takes none and has no host that would lose it. */
async function sendHome(by: By, a: Again, s: Signed): Promise<void> {
  const [home] = a.homes, { anchor } = by
  try { await sender(by.api)(home, s.raw) } catch (e: unknown) {
    if (e instanceof TrustRefused && e.state === "refused" && !by.targets.required.includes(home)) return
    throw e
  }
  const record = { ...a.record, iat: s.iat }
  if (a.kind === "pattern") {
    savePattern(anchor, home, { pattern: (record as unknown as PatternRecord).pattern, iat: s.iat, until: record.until })
    return
  }
  const copy = followCopy(record as unknown as FollowRecord)
  if (copy !== null) saveFollow(anchor, home, copy)
}

/** One tab of this browser at a time judges and sends; without the browser's locks the check alone stands. */
function alone<T>(anchor: string, job: () => Promise<T>): Promise<T> {
  const locks = (navigator as { locks?: LockManager }).locks
  return locks === undefined ? job() : locks.request(`cb.removal.${anchor}`, job) as Promise<T>
}

/** Reads the settings and the keys anew, between the gesture and the sending. Throws where the setting is newer than
 * the one shown (`known`), where the signer does not count any more, or where a further setting would end too. */
async function mustStillHold({ api, anchor, key, reading, signer }: By, a: Again, known: (iat: number) => boolean): Promise<void> {
  const got = await readRemoval(api, anchor, key, reading)
  if (got.state !== "read") throw new Error(got.state === "gone" ? CHANGED_TEXT : UNREAD_TEXT)
  const { left, able } = leftWithout(got.keys, key), counts = isWhole(a.kind) ? able : left
  const further = got.plan.signs.some((n) => !reading.plan.signs.some((o) => o.id === n.id))
  if (further || !counts.some((k) => k.credential_id === signer.credential_id) || !known(got.plan.top.get(a.id) ?? 0)) throw new Error(CHANGED_TEXT)
}

/** The rows of the run: one gesture each, over the record as it is but for its number and the key. */
export function itemsOf(by: By): SignItem[] {
  const { plan, keys } = by.reading
  return plan.signs.map((a): SignItem => {
    let signed: Signed | null = null
    // nothing newer than the record shown, but for its own successor where a send of that was tried
    const known = (iat: number): boolean => iat <= a.record.iat || (signed?.tried === true && iat === signed.iat)
    // this browser's own copies: another tab keeps what it sent there at once
    const mustHold = (): void => {
      if (!by.still() || !known(keptNumber(by.anchor, a.kind, a.homes[0] ?? "", keys))) throw new Error(CHANGED_TEXT)
    }
    return {
      id: a.id, what: isWhole(a.kind) ? a.label : `${a.label}: ${a.homes[0]}`, lines: [], on: true, until: a.record.until, seen: a.id,
      sign: async () => {
        if (signed === null) {
          mustHold()
          const iat = Math.max(nowSec(), a.record.iat + 1)
          // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
          signed = { raw: await signedAgain(a.kind, a.record, { signerKey: by.signer.credential_id, now: iat, rp: by.rp }), iat }
        }
        const ready = signed
        await alone(by.anchor, async () => {
          mustHold()
          await mustStillHold(by, a, known)
          mustHold()
          ready.tried = true
          await (isWhole(a.kind) ? sendWhole : sendHome)(by, a, ready)
        })
        return a.record.until
      },
    }
  })
}

/** Where the settings go. With the person's agents unread any home may have one: a refusal then counts everywhere. */
export function targetsOfReading(r: Judged, anchor: string): Targets {
  const to = targetsFor(r.data, r.mine, anchor)
  return r.mine === null ? { ...to, required: [...to.required, ...to.other], other: [] } : to
}
