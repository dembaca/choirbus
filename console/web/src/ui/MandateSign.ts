/** "Accept tasks from" signed by the person's own passkey (ADR-025's amendment of 2026-12-30, #1383): the
 * record the console builds and sends, the check before the gesture, what the confirm dialog shows and the
 * "not signed" mark of a mandate that only the bridge's entry stands for. The two-step save itself is
 * MandateSetting's in Homes.tsx: the signed record first, then the same choice over the login service. */
import type { ConsoleApi, KeysView } from "../api/types"
import { mandateEnvelope } from "../trust/build"
import { endNoted, loadMandate, noteEnd, saveMandate, type SavedMandate } from "../trust/mandateStore"
import { endsMandate } from "../trust/ownSettings"
import { MANDATE_NOTE_MAX, MANDATE_TERM } from "../trust/signedobj"
import { followSignerOf } from "./TrustFollow"
import type { Fresh } from "./freshLogin"
import type { LostHomes } from "./ownRead"
import { isCancelled } from "./signRun"
import { stillListed } from "./stillListed"
import { loadKey, sender } from "./TrustParts"

/** The days a mandate runs with no date picked, as the hosts' mandate posts do (mandate.DEFAULT_DAYS). */
export const MANDATE_DAYS = 7

/** What the person picked in the mandate's fields: the named home ("" ends the mandate, "this home's
 * coordinator"), the end date as typed ("" none) and the note. */
export interface MandateChoice { coordinator: string; untilDay: string; note: string }

/** The record's `until` (seconds): the picked day's start (UTC), `MANDATE_DAYS` out with no day picked, the
 * full term for the end — never past `MANDATE_TERM` after `iat` (the schema refuses it, `mandateProblem`
 * says it before the gesture). */
export function mandateUntilSec(c: MandateChoice, iat: number): number {
  if (c.coordinator.trim() === "") return iat + MANDATE_TERM
  const day = Date.parse(`${c.untilDay}T00:00:00Z`)
  return Number.isNaN(day) ? iat + MANDATE_DAYS * 86400 : day / 1000
}

/** Why the choice cannot be signed, or null: the rules the record itself has (`signedobj`), said before a
 * gesture is asked for. */
export function mandateProblem(c: MandateChoice, now: number): string | null {
  if (c.note.trim().length > MANDATE_NOTE_MAX) return `The note is longer than ${MANDATE_NOTE_MAX} characters.`
  const until = mandateUntilSec(c, now)
  if (c.coordinator.trim() !== "" && until <= now) return "The end date must lie after today."
  if (until > now + MANDATE_TERM) return "A mandate runs at most 30 days; pick an earlier date."
  return null
}

/** What the confirm dialog shows of the record: the named home, its end day and the note; the end names nobody
 * and carries none. */
export function mandateSay(c: MandateChoice, now: number): { coordinator: string; day: string; note: string } {
  const until = mandateUntilSec(c, now)
  const coordinator = c.coordinator.trim()
  return {
    coordinator,
    day: new Date(until * 1000).toISOString().slice(0, 10),
    note: coordinator === "" ? "" : c.note.trim(),
  }
}

/** The "not signed" mark of a standing mandate, until #1595 brings the hosts' word: it stands only where a
 * bridge entry holds but no signed record this browser knows matches it — rather nothing than something
 * wrong. `saved` may come from anywhere later; `ready`: a passkey of the person's can sign here. */
export function mandateUnsignedMark(saved: SavedMandate | null, standing: { home: string } | undefined,
  ready: boolean, now: number): "due" | null {
  if (!ready || standing === undefined) return null
  return saved !== null && saved.coordinator === standing.home && now < saved.until ? null : "due"
}

/** What a mandate is signed with: the console's API, the person's anchor, the login service's key list and
 * the login it goes under (`fresh`), for the fresh login before the passkey is asked for (#1383, #1812). */
export interface MandateBy { api: ConsoleApi; anchor: string; view: KeysView | null; fresh?: Fresh
  /** The homes whose newest mandate is by a passkey removed since (#1768). */
  lostMandate?: LostHomes
  /** Takes the key list where the passkey that signed is not on it any more. */
  onKeys?: (view: KeysView) => void
}

/** Has the passkey sign the record, sends it to the home's trust subject and only then keeps what was sent
 * in this browser; a cancelled gesture or a refused send keeps nothing. A record that went takes away the
 * note of an end still to sign (`noteEnd`). The login service's entry is the caller's second step
 * (MandateSetting in Homes.tsx). */
export async function signMandate(by: MandateBy, home: string, c: MandateChoice, now: number): Promise<SavedMandate> {
  const signer = followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname)
  if (by.anchor === "" || signer.key === null || signer.unsigned) throw new Error(signer.why ?? "This needs your passkey.")
  const iat = Math.max(now, (loadMandate(by.anchor, home)?.iat ?? 0) + 1, (by.lostMandate?.get(home) ?? 0) + 1)
  const until = mandateUntilSec(c, iat)
  const coordinator = c.coordinator.trim()
  const note = coordinator === "" ? "" : c.note.trim() // an end carries no note, whatever the field shows
  // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
  const raw = await mandateEnvelope({
    signer: by.anchor, signerKey: signer.key, home, coordinator, note, now: iat, until, rp: signer.rp,
  })
  await stillListed(by.api, signer.key, { ends: endsMandate({ coordinator }), onKeys: by.onKeys })
  await sender(by.api)(home, raw)
  const saved = { coordinator, until, note, iat }
  saveMandate(by.anchor, home, saved)
  noteEnd(by.anchor, home, null)
  return saved
}

/** What this browser last signed for the home, null where the passkey that signed it was removed: that counts nowhere. */
export function mandateKept(by: MandateBy | undefined, home: string): SavedMandate | null {
  const saved = by !== undefined && by.anchor !== "" ? loadMandate(by.anchor, home) : null
  return saved !== null && saved.iat <= (by?.lostMandate?.get(home) ?? 0) ? null : saved
}

/** The mandate that ended in the home with the passkey that signed it, before the day it ends (UTC): it can be signed anew,
 * to the start of that day (`mandateUntilSec`). Only by a copy of that very record: an older one does not say what ended.
 * None that the person ended here (`noteEnd`). */
export function mandateRemoved(by: MandateBy | undefined, home: string, now: number): SavedMandate | null {
  const lost = by?.lostMandate?.get(home)
  if (by === undefined || lost === undefined || endNoted(by.anchor, home, now)) return null
  const saved = loadMandate(by.anchor, home)
  return saved?.iat === lost && saved.coordinator !== "" && now < saved.until - saved.until % 86400 ? saved : null
}

/** Whether this browser noted an end of the home's mandate whose signed record did not arrive (#1383): with a
 * passkey that can sign (`ready`), the end stays something to save, on a fresh page too. Not where the mandate ended
 * with the passkey that signed it (`lostMandate`). */
export const mandateEndPending = (by: MandateBy | undefined, home: string, ready: boolean, now: number): boolean =>
  ready && by !== undefined && by.anchor !== "" && endNoted(by.anchor, home, now)
  && !(by.lostMandate?.has(home) === true && mandateKept(by, home) === null)

/** What stands beside the label while such an end is noted. */
export const MANDATE_END_PENDING = "end not signed yet"

/** The word of the status line once both steps went through. */
export const mandateSentText = (end: boolean): string => end
  ? "Sent. The hosts that pin your key end the mandate from their next look."
  : "Sent. The hosts that pin your key take this mandate from their next look."

/** The word of the line when the record went but the entry without a signature failed: the signature counts,
 * both steps are tried again by another click (#1383). */
export const mandateHalfText = (end: boolean, why: string): string => end
  ? `The record was sent; the entry without a signature could not be ended: ${why} Try both again.`
  : `The record was sent; the entry without a signature failed: ${why} Try both again.`

/** The word of the line when an end's record could not be signed but the entry without a signature was ended
 * anyway (both steps, always, #1383): the hosts that pin the key end it only once the record reaches them. */
export const mandateEndFailedText = (why: string): string =>
  `The record could not be signed: ${why} The entry without a signature was ended anyway; sign again.`

/** The word of the line when both steps of an end failed (#1383): the entry was not ended either, so
 * the line must not say it was; another click tries both again. */
export const mandateBothFailedText = (why: string, second: string): string =>
  `The record could not be signed: ${why} The entry without a signature failed too: ${second} Nothing was ended; try both again.`

/** Whether the passkey's gesture was cancelled (the browser's NotAllowed or Abort, what failureText names
 * "The gesture was cancelled.", or the passkey call's own "cancelled", as `signRun` reads it): nothing was
 * sent, so nothing may change (#1383) — neither step goes on. */
export const gestureCancelled = (e: unknown): boolean => isCancelled(e)
