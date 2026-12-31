import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react"
import { keepAnchor } from "./anchorWait"
import { useLaterMe } from "./laterMe"
import { usePolled, useWhile } from "./polled"
import { useAsks } from "./useAsks"
import { agentLight, useLive } from "./live"
import { readEvery, usePrompts } from "./usePrompts"
import type {
  AgentCard, AgentStatsRow, Ask, ConnState, ConsoleApi, FleetEvent, GroupsAnswer, Operator, Reading, ServicesAnswer, TheftNotice,
} from "./api/types"
import { AGENT_STATES } from "./api/types"
import { SignedOutError, Unavailable, signedOutState, startLogin, watchSignedOut } from "./api/http"
import { TopBar, type View } from "./ui/TopBar"
import { Footer } from "./ui/Footer"
import { AgentList } from "./ui/AgentList"
import { JoinHint, JoinPendingView, useJoinPending } from "./ui/JoinPending"
import { Asks } from "./ui/Asks"
import { NoticeBanner, Notices, openNotices } from "./ui/Notices"
import { PermissionPrompts, openPrompts } from "./ui/PermissionPrompts"
import { BusNotice, LiveContext, ReadingContext, answerShown, type Read } from "./ui/BusReading"
import { Detail } from "./ui/Detail"
import { ThreadDrawer } from "./ui/ThreadDrawer"
import { loadReads, saveReads, type Reads } from "./reads"
import { Glance } from "./ui/Glance"
import { GraphStrip, graphHeightPatch, graphPatch, listedMark, listedNames, runsOnPatch } from "./ui/GraphStrip"
import { Stats } from "./ui/Stats"
import { useGraphFull } from "./ui/graphFull"
import { useServices } from "./ui/Services"
import { Progress } from "./ui/Progress"
import { Homes } from "./ui/Homes"
import { AddAgentDrawer, useAddAgent } from "./ui/AddAgent"
import { isOpen, statsByAgent } from "./ui/agents"
import { promptFocusOf, agentOf, askPlace, asPlace, focusOf, loadedDeepLink, loadedPlace, neighbour, pushPlace, replacePlace,
  followPlace, type Place } from "./nav"
import { DEFAULT_PREFS, linkedPrefs, loadPrefs, picked, savePrefs, type Linked, type Prefs } from "./prefs"
import { useTheme } from "./theme"
import { underSwitches, useSwitchRead } from "./ui/RoleMarks"
import { nowSec } from "./ui/TrustParts"

/** The whole console (the agreed design, 2026-11-25; #283): a top bar with the
 * four views Agents (the start page, with the graph strip at its right edge,
 * #353), Asks, Progress (#326) and Stats, one live flock, the asks,
 * the chosen view, an agent's or an ask's detail as a drawer from the right
 * (not modal, the open agent in the address), and the footer
 * with the console's build (#182). It reads (ADR-015 stage 1) and writes one
 * thing, the owner's "Seen" on a warning about their own login key (RT-6.34),
 * which every page shows: the Asks page under its heading, every other page as
 * a banner above its content, and the Asks number counts it. Nothing here
 * posts: the answer buttons and the thread's reply field are visibly disabled
 * and answers stay in the humans' chat until answering gets its own build (#285).
 *
 * One connection state for the whole app (Fable's point 6): the flock
 * stream's own state shows in the top bar, every view's failed load in the
 * notice under it.
 *
 * A 503 is no error at first: after a restart the server is not ready until
 * it has read the fleet's replay, and the proxy in front answers 503 for it.
 * The top bar says "syncing…" and the app tries again every few seconds;
 * only a 503 that lasts longer than SYNC_GIVE_UP_MS is shown as an error. */
/** A call refused because the session ended (#526: http.ts already started
 * the login, or waits for the tab to be shown) or a 503 while syncing: no notice. */
function quiet(error: unknown, syncing: (error: unknown) => boolean): boolean {
  return error instanceof SignedOutError || syncing(error)
}

/** RT-6.43 step 1 (#526): a hidden tab whose session ended does not go to the
 * login by itself; it says so, and the login starts when it is shown or here. */
function SignedOutNotice() {
  const signedOut = useSyncExternalStore(watchSignedOut, signedOutState, signedOutState)
  if (signedOut !== "waiting") return null
  return (
    <div className="notice" role="alert">
      <span>Signed out: the console session ended.</span>
      <button type="button" onClick={startLogin}>Sign in again</button>
    </div>
  )
}

const SYNC_RETRY_MS = 3_000
const SYNC_GIVE_UP_MS = 120_000

/** Only the operators group may use today's four views and their reads; a `/v1/me`
 * without `operator` (an older server) is an operator. */
export function isOperator(me: Operator): boolean { return me.operator !== false }

/** Who the console is for once `/v1/me` answered (RT-6.43 step 1): an operator reads the
 * bus (`readsOn`); a member who is no operator reads her own sphere (`member`, ADR-035):
 * Agents, Asks, Progress and Manage, never Stats; anyone else gets the Manage page alone
 * (`homesOnly`). The view shown: Manage for such a person whatever the address says, the
 * Agents page for a member who asked for Stats, the Agents page until `/v1/me` answered. */
export function roleOf(me: Operator | null, asked: View): {
  readsOn: boolean; homesOnly: boolean; member: boolean; view: View
} {
  if (me === null) return { readsOn: false, homesOnly: false, member: false, view: "agents" }
  if (isOperator(me)) return { readsOn: true, homesOnly: false, member: false, view: asked }
  if (me.memberView === true) {
    return { readsOn: true, homesOnly: false, member: true, view: asked === "stats" ? "agents" : asked }
  }
  return { readsOn: false, homesOnly: true, member: false, view: "homes" }
}

/** The operators' own reads (the per-agent stats): on for an operator, never for a member. */
export function operatorReads(readsOn: boolean, member: boolean): boolean { return readsOn && !member }

// The owner's "Seen" and "Seen all" (RT-6.34): taken off the list at once, then read again; a
// refusal is said and the next read shows the notices again. "Seen all": the server confirms its
// own open list.
function useNoticeSeen(api: ConsoleApi, fail: (what: string, error: unknown) => void,
                       loadNotices: () => Promise<void>,
                       setNotices: (drop: (was: TheftNotice[]) => TheftNotice[]) => void) {
  const seen = useCallback(async (what: string, send: () => Promise<unknown>,
                                  drop: (was: TheftNotice[]) => TheftNotice[]) => {
    try {
      await send()
      setNotices(drop)
    } catch (error: unknown) {
      fail(what, error)
      throw error
    } finally {
      void loadNotices()
    }
  }, [fail, loadNotices, setNotices])
  const seeNotice = useCallback((id: string) =>
    seen("Seen", () => api.confirmNotice(id), (was) => was.filter((n) => n.id !== id)), [api, seen])
  const seeAllNotices = useCallback(() => seen("Seen all", () => api.confirmAllNotices(), () => []), [api, seen])
  return { seeNotice, seeAllNotices }
}

/** What went wrong with the last read, until it is dismissed. */
function PageNotice({ notice, onDismiss }: { notice: string | null; onDismiss: () => void }) {
  if (!notice) return null
  return (
    <div className="notice" role="alert">
      <span>{notice}</span>
      <button type="button" aria-label="dismiss" onClick={onDismiss}>×</button>
    </div>
  )
}

/** The bus is read and the fleet stream stands: only then is anything lit (#1644). */
const busLive = (reading: Reading, conn: ConnState): boolean => reading === "yes" && conn === "live"

/** #1547: a sent signed answer ends on the server at its `exp`, with no delivery to say so, so the asks
 * are read again while one is shown as sent. */
function useSentRefresh(on: boolean, asks: readonly Ask[], load: () => Promise<unknown>): void {
  const anySent = asks.some((a) => a.sent !== undefined)
  useWhile(on && anySent, () => {
    const timer = setInterval(() => { void load() }, 30_000)
    return () => { clearInterval(timer) }
  }, [anySent, load])
}

/** `initialMe`: null in the app; for tests, the person as if `/v1/me` had answered. */
export function App({ api, initialMe }: { api: ConsoleApi; initialMe: Operator | null }) {
  const [cards, setCards] = useState<AgentCard[]>([])
  // The theft notices about the operator's own login key (RT-6.34), read with the asks.
  const [notices, setNotices] = useState<TheftNotice[]>([])
  /** The fleet stream's first snapshot came: the cards are the whole fleet. */
  const [fleetSeen, setFleetSeen] = useState(false)
  const [me, setMe] = useState<Operator | null>(initialMe)
  // where the console stands: the view and the open drawer's agent or ask,
  // also the address (nav.ts); the cards and asks are looked up live
  const [place, setPlace] = useState<Place>(loadedPlace)
  // The operator reads (fleet, asks, notices, stats, groups) start only once `me` says so;
  // a person outside the operators group is on Manage whatever the address says.
  const { readsOn, homesOnly, member, view } = roleOf(me, place.view)
  // The permission prompts of the operator's own agents, and whether the bus is read (RT-6.43 step 15)
  const { prompts, reading, load: loadPrompts } = usePrompts(api, readsOn)
  const every = readEvery(reading)
  const [conn, setConn] = useState<ConnState>("connecting")
  const [notice, setNotice] = useState<string | null>(null)
  // bumped to reopen the stream and ask for the operator again after a 503
  const [attempt, setAttempt] = useState(0)
  const syncingSince = useRef<number | null>(null)
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (retryTimer.current) clearTimeout(retryTimer.current) }, [])

  /** True when the error was the server's "not ready yet" (a 503): the
   * top bar shows "syncing…" and one retry is scheduled — until the 503
   * has lasted SYNC_GIVE_UP_MS, then it is an error like any other. */
  const syncing = useCallback((error: unknown): boolean => {
    if (!(error instanceof Unavailable)) return false
    const now = Date.now()
    syncingSince.current ??= now
    if (now - syncingSince.current > SYNC_GIVE_UP_MS) return false
    setConn("syncing")
    if (!retryTimer.current) {
      retryTimer.current = setTimeout(() => {
        retryTimer.current = null
        setAttempt((n) => n + 1)
      }, SYNC_RETRY_MS)
    }
    return true
  }, [])

  // the lights (#1644): kept here, so no view, filter or grouping that comes or goes lights one
  const live = busLive(reading, conn)
  const { lit, take } = useLive(live)
  const onEvent = useCallback((event: FleetEvent) => {
    take(event)
    if (event.type === "snapshot") {
      setCards(inColumnOrder(event.cards))
      setFleetSeen(true)
    } else if (event.type === "card") {
      setCards((all) => inColumnOrder(all.filter((c) => c.name !== event.card.name).concat(event.card)))
    } else if (event.type === "drop") {
      setCards((all) => all.filter((c) => c.name !== event.name))
    }
  }, [take])
  const onState = useCallback((state: ConnState) => {
    if (state !== "error") {
      setConn(state)
      return
    }
    // An EventSource hides its status code; the probe finds a real 401
    // (http.ts sends the operator to the server's /login for it) or a 503
    // (syncing: the stream is opened again).
    api.me().then(() => { setConn("error") }, (error: unknown) => {
      if (!syncing(error)) setConn("error")
    })
  }, [api, syncing])
  useWhile(readsOn, () => api.watchFleet(onEvent, onState), [api, onEvent, onState, attempt])

  // The operator (GET /v1/me); the login itself is the server's — a failed
  // identity call is the one error a read-only console cannot wave away.
  useEffect(() => {
    let gone = false
    api.me()
      .then((who) => {
        syncingSince.current = null  // a load that answered: no longer syncing
        if (!gone) setMe((prev) => keepAnchor(prev, who))
      })
      .catch((error: unknown) => {
        if (!gone && !quiet(error, syncing)) {
          setConn("error")
          setNotice(`operator: ${error instanceof Error ? error.message : String(error)}`)
        }
      })
    return () => { gone = true }
  }, [api, syncing, attempt])

  // A person's anchor may come after the login (an operator's with the login's own record, up to
  // 30 s later; another person's when the server has learnt it from the login service): until
  // it does, /v1/me is asked again on the plan of anchorWait.ts (operators every 5 s for a
  // minute, others every 30 s for five minutes), so the pages that need the anchor (the Manage
  // page's key panes, "Your Passkeys") appear without a reload (RT-6.43 step 2); afterwards
  // today's "not known yet" line stays. A member's right to answer is waited for too (#1341).
  useLaterMe(api, me, setMe)

  const fail = useCallback((what: string, error: unknown) => {
    if (quiet(error, syncing)) return
    setNotice(`${what}: ${error instanceof Error ? error.message : String(error)}`)
  }, [syncing])
  const answered = useCallback(() => { syncingSince.current = null }, [])  // a load that answered: no longer syncing
  const { asks, loaded: asksLoaded, load: loadAsks } = useAsks(api, { on: readsOn, reading }, answered, fail)
  const loadNotices = useCallback(async () => {
    try {
      setNotices(await api.notices())
    } catch { /* none shown until the next read; an older server has no /v1/notices */ }
  }, [api])
  usePolled(readsOn, loadNotices, every)
  // the logins that wait (ADR-040 point 3.3): one poll, on every view
  const joins = useJoinPending(api, readsOn)
  const { seeNotice, seeAllNotices } = useNoticeSeen(api, fail, loadNotices, setNotices)
  // The per-agent numbers (#201, `GET /v1/agent-stats`): rows of own or
  // trusted agents only, read every 30 s like the asks; null until the first
  // answer, so a cell says "not read yet" rather than "another owner's".
  const [agentStats, setAgentStats] = useState<ReadonlyMap<string, AgentStatsRow> | null>(null)
  const statsRead = useRef(0)
  const loadAgentStats = useCallback(async () => {
    const mine = ++statsRead.current
    try {
      const rows = await api.agentStats()
      if (mine !== statsRead.current) return
      setAgentStats(statsByAgent(rows))
    } catch (error: unknown) {
      if (mine === statsRead.current) fail("agent stats", error)
    }
  }, [api, fail])
  // the per-agent stats are the operators' (a member's reader reads no STATS, ADR-035)
  usePolled(operatorReads(readsOn, member), loadAgentStats, every)
  // the service tiles of the Stats page and the mark on its tab (ADR-044)
  const services = useServices(api, operatorReads(readsOn, member))
  // An ask opens or closes between those reads: when an agent comes, goes or
  // states a different number of open asks, the asks are read again, 250 ms
  // later, so a burst of card changes costs one read.
  // The timer lives in a ref: a card event that changes nothing must not
  // cancel a read already scheduled.
  const askMark = useRef<string | null>(null)
  const askTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => {
    const mark = cards.map((c) => `${c.name}:${c.openAsks ?? "?"}`).sort().join(",")
    const changed = askMark.current !== null && askMark.current !== mark
    askMark.current = mark
    if (!changed) return
    if (askTimer.current !== null) clearTimeout(askTimer.current)
    askTimer.current = setTimeout(() => {
      askTimer.current = null
      void loadAsks()
    }, 250)
  }, [cards, loadAsks])
  useEffect(() => () => {
    if (askTimer.current !== null) clearTimeout(askTimer.current)
  }, [])

  // The places in the browser's history and address (nav.ts): every move pushes
  // one, the browser's Back and Forward come back through popstate. The live
  // flock and asks are looked up by name and id, so a drawer follows its agent.
  const placeNow = useRef(place)
  placeNow.current = place
  const go = useCallback((next: Place, push = true) => {
    setPlace(next)
    if (push) pushPlace(next); else replacePlace(next)
  }, [])
  useEffect(() => {
    replacePlace(placeNow.current)
    const back = (event: PopStateEvent) => { setPlace(asPlace(event.state) ?? loadedPlace()) }
    window.addEventListener("popstate", back)
    return () => { window.removeEventListener("popstate", back) }
  }, [])
  const { focus, askRow, agent } = placeShows(place, asks, cards)
  const [asksSeen, setAsksSeen] = useState(false)
  useEffect(() => { if (asks.length > 0) setAsksSeen(true) }, [asks])
  // a drawer for an agent that is not in the flock (a stale link, an agent
  // that left) closes; an ask whose agent is gone stays, alone
  useEffect(() => {
    if (!fleetSeen || agent !== null || focus !== null) return
    if (staleDrawer(place, askRow, asksSeen)) {
      go({ view: place.view }, false)
    }
  }, [fleetSeen, agent, askRow, asksSeen, place, focus, go])

  const openAgent = useCallback((card: AgentCard) => {
    const now = placeNow.current
    // a second click on the same agent closes the drawer
    setThreadAsk(null)
    setPostThread(null)              // another agent: no post's thread stays open (#796)
    go(now.agent === card.name && !now.ask ? { view: now.view } : { view: now.view, agent: card.name })
  }, [go])
  // a click on an ask (the panel's "Needs you", the drawer): the Asks page with
  // that ask unfolded and scrolled to (#669); the drawer closes with the view
  const showAsk = useCallback((row: Pick<Ask, "id" | "by">) => {
    setThreadAsk(null)
    setPostThread(null)              // another ask: no post's thread stays open (#796)
    go(askPlace(row))
  }, [go])
  // The thread drawer of an ask (#285, read only): the ask's id, not in the
  // address; it takes the drawer's place and closes with it. A post id an
  // ask's texts name opens the same drawer for its thread alone (#1624).
  const [threadAsk, setThreadAsk] = useState<string | null>(null)
  const [postThread, setPostThread] = useState<string | null>(null)
  const closeDetail = useCallback(() => {
    setThreadAsk(null)
    setPostThread(null)
    go({ view: placeNow.current.view })
  }, [go])
  // a view picked in the top bar closes the drawer
  const setView = useCallback((next: View) => { setThreadAsk(null); setPostThread(null); go({ view: next }) }, [go])
  const [listQuery, setListQuery] = useState("")
  // The "Add an agent" drawer (#799): its home and the person's homes (useAddAgent)
  const addAgent = useAddAgent(api)
  const openAddAgent = addAgent.openAt
  const { theme, toggle } = useTheme()

  // What the console remembers per person: the panel, the grouping, the folded
  // groups and the scope (prefs.ts), read once the operator is known.
  const person = me?.username ?? null
  const personNow = useRef(person)
  personNow.current = person
  // A channel header's deep link (`?group=home&open=<home>`, RT-6.6 step 7) shows the
  // list grouped by home with that home unfolded, for this page load only: the stored
  // prefs stay the operator's own picks (prefs.picked), never the link's.
  const [held, setHeld] = useState<{ stored: Prefs; link: Linked | null }>(
    () => ({ stored: DEFAULT_PREFS, link: loadedDeepLink() }))
  useEffect(() => { setHeld((was) => ({ stored: loadPrefs(person), link: was.link })) }, [person])
  const prefs = useMemo(() => linkedPrefs(held.stored, held.link), [held])
  const setPrefs = useCallback((patch: Partial<Prefs>) => {
    setHeld((was) => {
      const next = picked(was.stored, was.link, patch)
      savePrefs(personNow.current, next.stored)
      return next
    })
  }, [])
  // a narrow window starts with the panel folded until a pick is remembered
  const [narrow] = useState(() => {
    try { return window.matchMedia("(max-width: 899px)").matches } catch { return false }
  })
  // up to where each ask's thread was read, per person (reads.ts): the red count
  const [reads, setReadsState] = useState<Reads>({})
  useEffect(() => { setReadsState(loadReads(person)) }, [person])
  const onRead = useCallback((ask: string, posts: number) => { // replies by others seen
    setReadsState((was) => {
      if (was[ask] === posts) return was
      const { [ask]: _old, ...rest } = was
      const next = { ...rest, [ask]: posts }
      saveReads(personNow.current, next)
      return next
    })
  }, [])
  const panelFolded = prefs.panel === null ? narrow : prefs.panel === "folded"

  // The groups and the panel's numbers (`GET /v1/groups`), counted by the
  // server: read again when the grouping or scope changes, when a card's state
  // or home changes (250 ms later, so a burst costs one read), when the asks
  // change, when the bus is read again, and every 30 s.
  const [groups, setGroups] = useState<Read<GroupsAnswer>>({ answer: null, under: "wait" })
  const { unread, answer, counts } = readSoFar(reading, cards, groups, readsOn)
  const groupsRead = useRef(0)
  const loadGroups = useCallback(async () => {
    const mine = ++groupsRead.current
    try {
      const got = await api.groups(prefs.by, prefs.scope)
      if (mine === groupsRead.current) setGroups({ answer: got, under: reading })
    } catch (error: unknown) {
      if (mine === groupsRead.current) fail("groups", error)
    }
  }, [api, fail, prefs.by, prefs.scope, reading])
  useWhile(readsOn, () => {
    const timer = setInterval(loadGroups, 30_000)
    return () => { clearInterval(timer) }
  }, [loadGroups])
  useSentRefresh(readsOn, asks, loadAsks)
  // judging every home's switch costs a pass over the cards; `view`: a switch signed on Manage counts on the way back
  // the role buttons count what the switch counts: a pattern gone with its passkey, the records read back (RT-6.70)
  const switchRead = useSwitchRead(api, me)
  const listCards = useMemo(() => underSwitches(cards, me, nowSec(), switchRead), [cards, me, view, switchRead])
  const cardsMark = cards.map((c) => `${c.name}:${c.state}:${c.home}`).join(",")
  useWhile(readsOn, () => {
    const timer = setTimeout(() => { void loadGroups() }, 250)
    return () => { clearTimeout(timer) }
  }, [loadGroups, cardsMark, asks, me])

  // The agents of the list in the order shown (AgentList), for the arrow keys.
  const order = useRef<string[]>([])
  const onVisible = useCallback((names: string[]) => { order.current = names }, [])
  const threadRow = threadAsk ? asks.find((a) => a.id === threadAsk) ?? null : null
  const detail = drawerOpen(agent, askRow, threadRow, postThread)
  const graphFull = useGraphFull(view, prefs.graph, detail)
  useDrawerKeys({ detail, agent, view, order, closeDetail, go })

  // the permission prompts count beside the asks: they wait on the operator too
  const waitingPrompts = openPrompts(prompts).length
  const open = asks.filter(isOpen).length + waitingPrompts
  const forMe = asks.filter((a) => a.forMe && isOpen(a)).length + waitingPrompts
  const warnings = openNotices(notices).length

  return (
    <ReadingContext.Provider value={reading}><LiveContext.Provider value={live}><div className="app">
      <TopBar
        view={view} setView={setView}
        openAsks={open} asksLoaded={asksLoaded} forMe={forMe} warnings={warnings} joins={joins.count}
        conn={conn} operator={me?.username ?? "…"} homesOnly={homesOnly} member={member}
        services={services} theme={theme} onToggleTheme={toggle}
      />
      <main className="stage">
        {/* #1878: together, so the fullscreen graph can show them over itself */}
        <div className="stage__notices">
          <SignedOutNotice />
          <BusNotice reading={reading} on={readsOn} />
          <PageNotice notice={notice} onDismiss={() => setNotice(null)} />
          {/* RT-6.34: a warning about the operator's own login key on every page;
              the Asks page lists it under its heading, with "Seen" */}
          {view !== "asks" && <NoticeBanner notices={notices} onShow={() => setView("asks")} />}
        </div>
        <div className="solo">
          <div className="view">
            {view === "agents" && (
              <div className={"agents-page" + (panelFolded ? " agents-page--rail" : "")}>
                <Glance answer={answer} asks={asks} asksLoaded={asksLoaded} cards={cards} folded={panelFolded}
                  onFold={(folded) => setPrefs({ panel: folded ? "folded" : "open" })}
                  onShowAsk={showAsk} joins={joins.count} onShowJoins={() => setView("asks")} />
                <div className="agents-page__list">
                  <JoinHint count={joins.count} onShow={() => setView("asks")} />
                  <AgentList answer={answer} cards={listCards} asks={asks} stats={agentStats}
                    prefs={prefs} onPrefs={setPrefs} query={listQuery} onQuery={setListQuery}
                    selected={agent?.name ?? null} panelFolded={panelFolded} lit={lit}
                    onOpenAgent={openAgent} onVisible={onVisible} onAddAgent={() => { openAddAgent("") }} />
                </div>
                {/* #353: the graph of the list's scope and search, folded at
                    start; its libraries load when it unfolds */}
                <GraphStrip open={prefs.graph === "open"} onToggle={(o) => setPrefs(graphPatch(o))}
                  height={prefs.graphHeight} onHeight={(px) => setPrefs(graphHeightPatch(px))}
                  runsOn={prefs.runsOn === "on"} onRunsOn={(on) => setPrefs(runsOnPatch(on))}
                  api={api} scope={prefs.scope} query={listQuery} listed={listedMark(answer)} names={listedNames(answer)}
                  cards={cards} fleetSeen={fleetSeen}
                  selected={agent?.name ?? null} lit={lit} theme={theme} onOpenAgent={openAgent} onFail={fail}
                  fullscreen={{ on: graphFull.on, onToggle: graphFull.toggle, onEmpty: closeDetail, openAsks: open, asksLoaded }} />
              </div>
            )}
            {view === "asks" && <Asks api={api} asks={asks} cards={cards} reads={reads} operator={me}
              waitingPrompts={waitingPrompts}
              notices={<><JoinPendingView waiting={joins.waiting} now={joins.now} /><Notices notices={notices} agentLogins={joins.waiting?.agent_logins} onSeen={seeNotice} onSeenAll={seeAllNotices} /><PermissionPrompts prompts={prompts} api={api} operator={me} onAnswered={() => { void loadPrompts() }}
                focus={promptFocusOf(place)}
                loaded={reading === "yes"} onClearFocus={() => { go({ view: "asks" }) }} /></>}
              onThread={(row) => { setPostThread(null); setThreadAsk(row.id) }} onAnswered={() => { void loadAsks() }}
              onOpenThread={(id) => { setThreadAsk(null); setPostThread(id) }}
              focus={focus} loaded={asksLoaded} onClearFocus={() => { go({ view: "asks" }) }}
              prefs={prefs} onPrefs={setPrefs} onFollow={(home) => { go(followPlace(home)) }} onManage={() => { go({ view: "homes" }) }} />}
            <ProgressOrStats view={view} api={api} me={me} cards={cards} reads={counts} unread={unread} prefs={prefs} onPrefs={setPrefs} onFail={fail} services={services}
              onAddAgent={openAddAgent} follow={place.follow} onMe={(who) => { setMe((prev) => keepAnchor(prev, who)) }} />
          </div>
        </div>
      </main>
      {/* #283: the detail is a drawer from the right, not modal: the page
          behind stays usable, a click on another agent swaps its content */}
      {detail && (
        <aside className="drawer drawer--detail" aria-label="Detail">
          {postThread
            ? <ThreadDrawer api={api} postId={postThread} operator={me} cards={cards} onClose={closeDetail} onRead={onRead} onFail={fail} />
            : threadRow
            ? <ThreadDrawer api={api} ask={threadRow} operator={me} cards={cards} onClose={closeDetail} onRead={onRead} onFail={fail} />
            : <Detail api={api} card={agent} ask={askRow} asks={asks} cards={cards} stats={agentStats} light={agentLight(agent, lit)}
                onClose={closeDetail} onFail={fail} onShowAsk={showAsk} me={me} read={switchRead} />}
        </aside>
      )}
      <AddAgentDrawer state={addAgent} me={me} cards={cards} reads={counts} />
      <Footer build={me?.build ?? null} />
    </div></LiveContext.Provider></ReadingContext.Provider>
  )
}

/** Esc closes the drawer; arrow up and down move to the next agent of the list
 * — never while the keys belong to a field. */
function useDrawerKeys({ detail, agent, view, order, closeDetail, go }: {
  detail: boolean
  agent: AgentCard | null
  view: View
  order: { readonly current: string[] }
  closeDetail: () => void
  go: (next: Place) => void
}): void {
  useEffect(() => {
    if (!detail) return
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        closeDetail()
      } else if ((event.key === "ArrowDown" || event.key === "ArrowUp")
                 && !event.metaKey && !event.ctrlKey && !event.altKey && view === "agents") {
        const el = event.target instanceof Element ? event.target : null
        if (el?.closest("input, textarea, select, [contenteditable]")) return
        const next = neighbour(order.current, agent?.name ?? null, event.key === "ArrowDown" ? 1 : -1)
        if (next) {
          event.preventDefault()
          go({ view, agent: next })
        }
      }
    }
    window.addEventListener("keydown", key)
    return () => { window.removeEventListener("keydown", key) }
  }, [detail, agent, view, order, closeDetail, go])
}

/** `unread`: no agent came and the bus is not read, so the server's counts are zeros that say nothing: no
 * `answer` then, nor one without agents from that time once the bus is read, and the cards count no agents
 * (`counts`). */
export function readSoFar(reading: Reading, cards: readonly AgentCard[], groups: Read<GroupsAnswer>, on: boolean) {
  const unread = reading !== "yes" && cards.length === 0
  const some = (groups.answer?.glance.flock.total ?? 0) > 0
  return { unread, answer: unread ? null : answerShown(groups, some, reading), counts: on && !unread }
}

/** Whether the drawer is open at all: an agent, an ask's row, its thread or a post's. */
function drawerOpen(agent: AgentCard | null, askRow: Ask | null, threadRow: Ask | null,
                    postThread: string | null): boolean {
  return agent !== null || askRow !== null || threadRow !== null || postThread !== null
}

/** A drawer the place names that nothing can fill. A link to a permission prompt names an agent and no drawer. */
function staleDrawer(place: Place, askRow: Ask | null, asksSeen: boolean): boolean {
  if (place.prompt !== undefined) return false
  return place.ask ? askRow === null && asksSeen : place.agent !== undefined
}

/** What a place shows: on the Asks page the ask to unfold (#669), never a drawer;
 * elsewhere the drawer's ask and its agent, looked up live. */
function placeShows(place: Place, asks: readonly Ask[], cards: readonly AgentCard[]):
  { focus: ReturnType<typeof focusOf>; askRow: Ask | null; agent: AgentCard | null } {
  if (place.prompt !== undefined) return { focus: null, askRow: null, agent: null }   // a prompt's link: no drawer
  const focus = focusOf(place)
  if (focus) return { focus, askRow: null, agent: null }
  const askRow = asks.find((a) => a.id === place.ask) ?? null
  return { focus, askRow, agent: agentOf(place, cards, askRow?.by) }
}

/** The list's order = the state words in AGENT_STATES' order (the server's
 * precedence, offline last); unknown states sort after. */
function inColumnOrder(all: AgentCard[]): AgentCard[] {
  const rank = new Map(AGENT_STATES.map((s, i) => [s, i]))
  return [...all].sort((a, b) =>
    (rank.get(a.state) ?? 99) - (rank.get(b.state) ?? 99) || a.name.localeCompare(b.name))
}

/** The Progress (#326) or the Stats view, whichever is the place's; neither for another view. */
function ProgressOrStats({ view, api, me, cards, reads, unread, prefs, onPrefs, onFail, onAddAgent, follow, onMe, services }: {
  view: View
  services: ServicesAnswer | null
  /** `/v1/me` as it answered after the Manage page's fresh login in a pop-up (#1594). */
  onMe: (me: Operator) => void
  /** The home whose follow form the Manage page opens (RT-6.54 step 9, nav.followPlace). */
  follow?: string
  api: ConsoleApi
  me: Operator | null
  cards: AgentCard[]
  /** Whether the console reads the bus for this person: only then do the cards count agents. */
  reads: boolean
  /** Nothing was read from the bus (readSoFar): no figure and no count of agents. */
  unread: boolean
  prefs: Prefs
  onPrefs: (patch: Partial<Prefs>) => void
  onFail: (what: string, error: unknown) => void
  onAddAgent: (home: string) => void
}) {
  if (view === "progress") return <Progress api={api} prefs={prefs} onPrefs={onPrefs} onFail={onFail} />
  if (view === "stats") return <Stats api={api} unread={unread} onFail={onFail} range={prefs.range} onRange={(range) => onPrefs({ range })} services={services} />
  if (view === "homes") return <Homes api={api} me={me} cards={reads ? cards : undefined} onAddAgent={onAddAgent} follow={follow} onMe={onMe} />
  return null
}
