// The fresh login in a pop-up (#1594, RT-6.52 step 1b): "Sign", "Add passkey" and removing a passkey need a login
// of at most 10 minutes. Where the page knows its login is older, the click opens the console's own fresh login
// (`/login?fresh=1`, as "Sign in again") in a pop-up instead of leaving the page, waits for it, reads `/v1/me` again
// and goes on with what was clicked: the unsigned picks stay. The rule itself is the server's and stays.
import { keepAnchor } from "../anchorWait"
import type { ConsoleApi, Operator } from "../api/types"
import type { Note } from "./useApprovals"

/** Where the pop-up's login returns to: the web app, which tells the page that opened it and does not start. */
export const FRESH_PARAM = "fresh-login"
const FRESH_BACK = `/?${FRESH_PARAM}=1`
/** The message the pop-up sends to the page that opened it, same origin only. */
export const FRESH_MESSAGE = "cb-fresh-login"
const DEFAULT_FRESH = "/login?fresh=1"
/** How often the page looks whether the person closed the pop-up. */
export const CLOSED_POLL_MS = 500

export type FreshEnd = "done" | "blocked" | "closed"
type FreshNote = Exclude<FreshEnd, "done"> | "other"

/** What stands beside the button when no fresh login came. */
export const FRESH_NOTES: Record<FreshNote, string> = {
  blocked: "Sign-in pop-up blocked.",
  closed: "Sign-in closed.",
  other: "Another person is signed in.",
}

/** The login is older than the 10 minutes (as `/v1/me` said when it was read). */
export const loginOld = (me: Operator, now = Date.now()): boolean =>
  me.loginFreshUntil !== undefined && now >= me.loginFreshUntil

/** The fresh login that returns to the pop-up's own page. */
export function freshHref(me: Pick<Operator, "freshLogin">): string {
  const base = me.freshLogin ?? DEFAULT_FRESH
  return `${base}${base.includes("?") ? "&" : "?"}back=${encodeURIComponent(FRESH_BACK)}`
}

type Win = Pick<Window, "open" | "addEventListener" | "removeEventListener" | "location">

/** Opens the fresh login in a pop-up, synchronously (a browser lets only a click open one), and settles once it
 * returned ("done", the page closes the pop-up), the browser refused to open it ("blocked") or the person closed
 * it ("closed"). */
export function openFreshLogin(href: string, win: Win = window): Promise<FreshEnd> {
  const pop = win.open(href, "cb-fresh-login", "popup,width=520,height=720")
  if (pop === null) return Promise.resolve("blocked")
  return new Promise((resolve) => {
    const end = (how: FreshEnd): void => {
      clearInterval(timer)
      win.removeEventListener("message", onMessage)
      resolve(how)
    }
    const onMessage = (e: MessageEvent): void => {
      if (e.origin !== win.location.origin || e.source !== pop) return
      if ((e.data as { type?: unknown } | null)?.type !== FRESH_MESSAGE) return
      try { pop.close() } catch { /* closed already */ }
      end("done")
    }
    const timer = setInterval(() => { if (pop.closed) end("closed") }, CLOSED_POLL_MS)
    win.addEventListener("message", onMessage)
  })
}

/** The pop-up's side, before the app starts: a page opened for a fresh login tells its opener and is closed by
 * it (true: do not start the app). Without an opener of this origin the app starts as usual, without the mark. */
export function announceFreshLogin(win: Window = window): boolean {
  const q = new URLSearchParams(win.location.search)
  if (q.get(FRESH_PARAM) !== "1") return false
  q.delete(FRESH_PARAM)
  const rest = q.toString()
  win.history.replaceState(win.history.state, "", win.location.pathname + (rest ? `?${rest}` : ""))
  const opener = win.opener as Window | null
  try {
    if (opener === null || opener.location.origin !== win.location.origin) return false
    opener.postMessage({ type: FRESH_MESSAGE }, win.location.origin)
  } catch { return false }
  // the opener closes it; should it be gone meanwhile, the pop-up closes itself
  setTimeout(() => { win.close() }, 2_000)
  return true
}

export const said = (what: FreshNote): Note => ({ text: FRESH_NOTES[what], login: null })

/** `/v1/me` names another person than the click was made as: another username, or another anchor where one was
 * known. Nothing of the click goes on then. */
export const otherPerson = (me: Operator, read: Operator): boolean =>
  read.username !== me.username || (me.anchor !== undefined && read.anchor !== undefined && read.anchor !== me.anchor)

/** What the click goes on with after the pop-up: the fresh `me` of the same person, else why not. */
function afterPopUp(me: Operator, read: Operator, who: Operator): Operator | Note {
  if (otherPerson(me, read)) return said("other")
  return loginOld(who) ? said("closed") : who
}

/** `me` where its login is fresh; else the fresh login in a pop-up and `/v1/me` read again (told to `onMe`), or
 * why none came. `force`: the server refused the login as too old though the page held it fresh. A pop-up closed
 * by hand counts once `/v1/me` says the login is fresh (its message may not have come back); a blocked one offers
 * the plain fresh login, which leaves the page. */
export async function freshLogin(api: Pick<ConsoleApi, "me">, me: Operator, onMe?: (me: Operator) => void,
                                 { force = false, win }: { force?: boolean; win?: Win } = {}): Promise<Operator | Note> {
  if (!force && !loginOld(me)) return me
  // nothing is awaited before the pop-up opens
  const end = await openFreshLogin(freshHref(me), win)
  // closed while the page held its login fresh: /v1/me cannot tell a new login from the old one
  return end === "done" || (end === "closed" && !force) ? reread(api, me, onMe) : notFresh(me, end)
}

/** Why no fresh login came: a blocked pop-up offers the plain fresh login, which leaves the page. */
const notFresh = (me: Operator, end: FreshEnd): Note =>
  end === "blocked" ? { text: FRESH_NOTES.blocked, login: me.freshLogin ?? DEFAULT_FRESH } : said("closed")

/** `/v1/me` once more after the pop-up, told to `onMe`. */
async function reread(api: Pick<ConsoleApi, "me">, me: Operator, onMe?: (me: Operator) => void): Promise<Operator | Note> {
  const read = await api.me().catch(() => null)
  if (read === null) return said("closed")
  const who = keepAnchor(me, read)
  onMe?.(who)
  return afterPopUp(me, read, who)
}

export const isNote = (x: Operator | Note): x is Note => "text" in x

/** Whose login a send outside the signing hooks goes under (#1812): the follow, the mandate and the coordinator
 * switch. */
export interface Fresh { me: Operator; onMe?: (me: Operator) => void }

/** Whether a send under this login opens the pop-up first: the gesture after it starts within no click. */
export const popsUp = (fresh: Fresh | undefined): fresh is Fresh => fresh !== undefined && loginOld(fresh.me)

/** The fresh login before a passkey is asked for (#1812), for those sends: where the page knows its login is
 * older than the 10 minutes, the pop-up comes first (`thenFresh`, as for the approvals) — else the passkey was
 * asked for and the send refused only then. True: go on. False: none came, and `setNote` says why. Without
 * `fresh` the page does not know how old the login is: go on, the server says it. */
export async function freshFirst(api: Pick<ConsoleApi, "me">, fresh: Fresh | undefined,
                                 signing: { setBusy: (b: boolean) => void; setNote: (n: Note | null) => void }): Promise<boolean> {
  if (!popsUp(fresh)) return true
  return thenFresh({ api, me: fresh.me, onMe: fresh.onMe }, signing, () => Promise.resolve(true))
}

/** The login window before a save (#1812), written once for the saves that share it: before the passkey, a
 * login older than 10 minutes would have the send refused after the gesture. The pop-up opens inside the
 * click — nothing is awaited before `freshFirst` opens it, a browser lets only a click open one — then the page must
 * still be open. Returns the byClick flag (the gesture starts within the click) and when the gesture began,
 * or null to stop: no fresh login came (`setNote` says why) or the page went. `setBusy(true)` marks the
 * gesture; the caller sets it false when the save ends. */
export async function loginWindow(api: Pick<ConsoleApi, "me">, fresh: Fresh | undefined, left: () => boolean,
                                  signing: { setBusy: (b: boolean) => void; setNote: (n: Note | null) => void }): Promise<{ byClick: boolean; began: number } | null> {
  const byClick = !popsUp(fresh)
  if (!await freshFirst(api, fresh, signing) || left()) return null
  signing.setBusy(true) // one gesture at a time: a second click starts no second passkey request
  return { byClick, began: Date.now() }
}

/** For the signing hooks: busy while the pop-up is open, the note where none came, else `again` with the fresh
 * login. `force` as in `freshLogin`. */
export async function thenFresh(
  { api, me, onMe, force }: { api: Pick<ConsoleApi, "me">; me: Operator; onMe?: (me: Operator) => void; force?: boolean },
  { setBusy, setNote }: { setBusy: (b: boolean) => void; setNote: (n: Note | null) => void },
  again: (me: Operator) => Promise<boolean>,
): Promise<boolean> {
  setBusy(true)
  setNote(null)
  const got = freshLogin(api, me, onMe, { force }).catch((e: unknown): Note => ({ text: e instanceof Error ? e.message : String(e), login: null }))
  const who = await got
  setBusy(false)
  if (isNote(who)) { setNote(who); return false }
  return again(who)
}
