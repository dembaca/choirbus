import { useState } from "react"
import type { AgentLogins, TheftNotice } from "../api/types"
import { since } from "../clock"

// The theft notice in the console (RT-6.34, the ADR-015 addition of 2026-11-29 "a theft notice
// stays until its owner confirms it"): the login service's record that the operator's own login
// key was used from two networks. The Asks page lists it under its heading with "Seen"; every
// other page shows a one-line banner above its content that leads there, and the Asks number in
// the top bar counts it. A copied one stays until its owner says "Seen" (in any browser: the
// login service keeps the confirmation, and the notice is gone in every browser of that owner) or
// 30 days pass; a moved one is a report and goes after a day. "Seen" is the console's one write;
// nothing is kept in this browser.

const WHAT = { session: "Keycloak session", host_key: "host key" } as const

/** The notices still to show: those within their life. */
export function openNotices(notices: readonly TheftNotice[], nowMs = Date.now()): TheftNotice[] {
  return notices.filter((n) => n.exp > nowMs)
}

/** The notice's one line: what happened to which agent's login key. */
export function noticeHeadline(n: TheftNotice): string {
  const agent = n.agent ?? "your agent"
  return n.verdict === "copied"
    ? `Your login key was copied: ${agent}`
    : `Your login key was used from another network: ${agent}`
}

/** What the notice tells the operator, and what only they can do. */
export function noticeText(n: TheftNotice): string {
  const agent = n.agent ?? "your agent"
  if (n.verdict === "moved") {
    return `The ${WHAT[n.kind]} of ${agent} was used from another network. Nothing is refused; ` +
      "if that was not you, treat it as a copy."
  }
  return n.kind === "host_key"
    ? `The host key of ${agent} was used from two networks in turn, so a copy may be in use. ` +
      "Rotate the host key: type /choirbus:join rotate in a session of the same console on that " +
      "machine, in the same corral sandbox (or outside corral, as it ran). Rotate every other console's " +
      "key on that machine as well: the store keeps the old shared key for hosts before 0.131.0 and for " +
      "a console that has no key of its own yet. The rotate revokes nothing at Keycloak, so a copy of " +
      "the token keeps working: end all your agents' logins too, then restart every agent on that machine."
    : `The Keycloak session of ${agent} was used from two networks in turn, so the bus refuses it. ` +
      "If that was not you, end all your agents' logins."
}

/** How a person ends all their agents' logins (#1378), under a copied notice. Only the application's
 * Remove access does: before Keycloak 26.5 a sign-out under Device activity leaves the agents'
 * offline logins running. The sign-out comes after it, for the next approval: in a browser still
 * signed in that joins the same Keycloak session, which the login service refuses for 30 minutes
 * once it was used as a copy. The address and the client id are the console's own served settings,
 * never an agent's words; without them the page is named in words. */
function EndLogins({ at }: { at: AgentLogins | null | undefined }) {
  return (
    <span className="asks__meta small muted">
      To end all your agents' logins, open {at
        ? <><a href={at.page} target="_blank" rel="noopener noreferrer">your Keycloak account page, Applications</a>, there the application with the client ID <code>{at.client_id}</code>,</>
        : <>your Keycloak account page, Applications, there the application with your agents' client ID (your operator knows it),</>
      } and choose Remove access. This ends them on every machine; each agent then needs a new approval.
      Before you approve, sign out of that page or use a private window: in the same browser session the
      bus may refuse the new login for up to 30 minutes. Credentials already issued work for up to 15 more minutes.
    </span>
  )
}

/** The state chip: a copied notice waits for its owner (the danger style, as an expired ask's),
 * a moved one is a report of a day (no colour: neither all-clear nor alarm). */
function stateChip(n: TheftNotice) {
  return n.verdict === "copied"
    ? <span className="chip chip--danger" title={`kept until you say Seen, at most until ${new Date(n.exp).toLocaleDateString()}`}>unconfirmed</span>
    : <span className="chip" title="a report: it goes after a day">until {new Date(n.exp).toLocaleTimeString()}</span>
}

/** The list with "Seen", on the Asks page under its heading. */
export function Notices({ notices, agentLogins, onSeen, onSeenAll, nowMs = Date.now() }: {
  notices: readonly TheftNotice[]
  /** Where all the agents' logins end, as the console serves it; null or absent: said in words. */
  agentLogins?: AgentLogins | null
  /** The owner's "Seen" (`POST /v1/notices/confirm`); rejects when it was not taken. */
  onSeen: (id: string) => Promise<void>
  /** "Seen all" (`POST /v1/notices/confirm-all`): every open warning of the owner, never an ask;
   * rejects when it was not taken. Without it the page shows no such button. */
  onSeenAll?: () => Promise<void>
  nowMs?: number
}) {
  const [sending, setSending] = useState<ReadonlySet<string>>(new Set())
  const [sendingAll, setSendingAll] = useState(false)
  const rows = openNotices(notices, nowMs)
  if (rows.length === 0) return null
  const seen = (id: string) => {
    setSending((was) => new Set([...was, id]))
    onSeen(id).catch(() => { /* the app says why; the row stays until the next read */ })
      .finally(() => { setSending((was) => new Set([...was].filter((x) => x !== id))) })
  }
  const seenAll = () => {
    setSendingAll(true)
    onSeenAll?.().catch(() => { /* the app says why; the rows stay until the next read */ })
      .finally(() => { setSendingAll(false) })
  }
  return (
    <section className="panel notices" aria-label="Login warnings">
      {onSeenAll && rows.length > 1 && (
        <div className="notices__all">
          <button type="button" className="asks__thread" disabled={sendingAll}
            title="You have seen all of these warnings: they go in every browser of yours"
            onClick={seenAll}>Seen all ({rows.length})</button>
        </div>
      )}
      <ul className="asks__list">
        {rows.map((n) => (
          <li key={n.id} className="asks__item notices__item">
            <div className="asks__row">
              <span className="asks__chip">
                <span className="chip chip--for-me" title="about your own login key">for you</span>
              </span>
              <span className="asks__main">
                <span className="asks__need">{noticeHeadline(n)}</span>
                <span className="asks__meta small muted">{noticeText(n)}</span>
                {n.verdict === "copied" && <EndLogins at={agentLogins} />}
                <span className="asks__meta small muted">{WHAT[n.kind]} · {n.verdict}</span>
              </span>
              <span className="asks__age num muted">{since(n.at, nowMs)}</span>
              <span className="asks__state">{stateChip(n)}</span>
              <button type="button" className="asks__thread" disabled={sending.has(n.id)}
                title="You have seen it: it goes in every browser of yours"
                onClick={() => { seen(n.id) }}>Seen</button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}

/** The one line on every page but Asks, above its content, until the notice is seen there: an
 * operator on the Agents or Stats page learns of it too. Not dismissable: only "Seen" ends it. */
export function NoticeBanner({ notices, onShow, nowMs = Date.now() }: {
  notices: readonly TheftNotice[]
  /** Goes to the Asks page, where "Seen" is. */
  onShow: () => void
  nowMs?: number
}) {
  const rows = openNotices(notices, nowMs)
  if (rows.length === 0) return null
  const copied = rows.filter((n) => n.verdict === "copied").length
  const line = rows.length === 1
    ? noticeHeadline(rows[0])
    : `${rows.length} warnings about your login key` + (copied > 0 ? `, ${copied} of them copied` : "")
  return (
    <div className="notice notice--login" role="alert" aria-label="Login warning">
      <span>{line}.</span>
      <button type="button" onClick={onShow}>Show on Asks</button>
    </div>
  )
}
