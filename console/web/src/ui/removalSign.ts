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
import { keptNumber, planRemoval, type Again, type RemovalPlan } from "./removal"
import { StaleLogin, type SignItem } from "./signRun"
import { CHANGED_TEXT } from "./standing"
import { followSignerOf } from "./TrustFollow"
import { loadKey, nowSec, sender } from "./TrustParts"

/** What the dialog knows. `gone`: the key is off the list already. */
export type Reading =
  | { state: "reading" | "unread" | "gone" }
  | { state: "read"; plan: RemovalPlan; keys: KeysView; data: HomesAnswer; mine: MyAgent[] | null }

/** Reads the person's own records, keys, homes and agents. Whatever fails, "could not be read", never "nothing ends". */
export async function readRemoval(api: ConsoleApi, anchor: string, key: PersonKey): Promise<Reading> {
  try {
    const [own, keys, data, mine] = await Promise.all([api.trustOwn(), api.keysList(), api.homes(), api.myAgents()])
    if (!keys.keys.some((k) => k.credential_id === key.credential_id)) return { state: "gone" }
    if (own?.state === "reading") return { state: "reading" }
    if (own?.state !== "complete") return { state: "unread" }
    const records = own.records.map((r) => ({ home: r.home, raw: unb64u(r.envelope) }))
    return { state: "read", plan: await planRemoval({ anchor, key, keys, records, data, mine, now: nowSec() }), keys, data, mine }
  } catch { return { state: "unread" } }
}

/** The other key that signs: the one this browser made while it is listed, else the first. */
export function otherKey(keys: KeysView, anchor: string, removed: PersonKey, here: string): { key: PersonKey; rp: string } | null {
  const left = keys.keys.filter((k) => k.credential_id !== removed.credential_id)
  const { key, rp } = followSignerOf({ ...keys, keys: left }, loadKey(anchor)?.cred ?? null, here)
  const by = left.find((k) => k.credential_id === key)
  return by === undefined ? null : { key: by, rp }
}

interface By { api: ConsoleApi; anchor: string; keys: KeysView; signer: PersonKey; rp: string; targets: Targets; still: () => boolean }

/** A signed envelope on its way: what one gesture gave, sent again without another one where a home lacks it. */
interface Signed { raw: Bytes; iat: number; sent?: Delivery }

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

/** The rows of the run: one gesture each, over the record as it is but for its number and the key. */
export function itemsOf(plan: RemovalPlan, by: By): SignItem[] {
  return plan.signs.map((a): SignItem => {
    let signed: Signed | null = null
    const whole = a.kind === "chat-approvals" || a.kind === "foreign-requests"
    const mustHold = (): void => {
      if (!by.still() || keptNumber(by.anchor, a.kind, a.homes[0] ?? "", by.keys) > a.record.iat) throw new Error(CHANGED_TEXT)
    }
    return {
      id: a.id, what: whole ? a.label : `${a.label}: ${a.homes[0]}`, lines: [], on: true, until: a.record.until, seen: a.id,
      sign: async () => {
        if (signed === null) {
          mustHold()
          const iat = Math.max(nowSec(), a.record.iat + 1)
          // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
          const raw = await signedAgain(a.kind, a.record, { signerKey: by.signer.credential_id, now: iat, rp: by.rp })
          mustHold()
          signed = { raw, iat }
        }
        if (!by.still()) throw new Error(CHANGED_TEXT)
        await (whole ? sendWhole : sendHome)(by, a, signed)
        return a.record.until
      },
    }
  })
}

export const targetsOfReading = (r: Extract<Reading, { state: "read" }>, anchor: string): Targets => targetsFor(r.data, r.mine, anchor)
