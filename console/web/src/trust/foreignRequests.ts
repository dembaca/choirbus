// "Yes, and here" on the host's ask for a held foreign request (ADR-045, #1495): the record the page signs, built on
// the card's record in force, and when the page may offer it. The host's twin is mcp/src/choirbus/foreignrequests.py;
// both are held to tests/vectors/foreign-requests.json (`approve_here`, `yes_here_offered`).
import { FOREIGN_HOMES_MAX, FOREIGN_PEOPLE_MAX, type ForeignRequests, normalAnchor } from "./signedobj"

/** A record the page signs holds 30 days from its `iat`, as "Renew" (APPROVALS_TERM). */
export const RENEW_SEC = 30 * 24 * 3600

export type Approved = ForeignRequests & { until: number; iat: number }

/** Whether the page may offer "Yes, and here": only with the record in force on the card (`iat` above 0), and only
 * when neither this browser nor any agent knows a higher number than the card's (`knownIat`). */
export function yesHereOffered(cardIat: number, hasRecord: boolean, knownIat = 0): boolean {
  return cardIat > 0 && hasRecord && knownIat <= cardIat
}

/** The `default`, `homes`, `until` and `iat` of the record that adds `person` to `home`, built on the card's record
 * (verified first): every other entry unchanged; a home without an entry of its own gets one with the default's
 * level. null where the record would pass its bounds or `person` is no anchor: then "Once" and "No" only. */
export function approveHere(record: ForeignRequests & { iat: number }, home: string, person: string, now: number): Approved | null {
  const who = normalAnchor(person)
  if (who === "") return null
  const homes = record.homes.map((e) => ({ home: e.home, level: e.level, people: [...e.people] }))
  let entry = homes.find((e) => e.home === home)
  if (entry === undefined) {
    entry = { home, level: record.default, people: [] }
    homes.push(entry)
  }
  if (!entry.people.includes(who)) entry.people.push(who)
  const people = homes.reduce((n, e) => n + e.people.length, 0)
  if (homes.length > FOREIGN_HOMES_MAX || people > FOREIGN_PEOPLE_MAX) return null
  const iat = Math.max(now, record.iat + 1)
  return { default: record.default, homes, until: iat + RENEW_SEC, iat }
}
