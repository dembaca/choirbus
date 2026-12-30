import { useEffect, useState } from "react"
import type { ConsoleApi, HomesAnswer, KeysView, Operator } from "../api/types"
import { ApprovalsCell, ApprovalsSelect, memberApprovals, SignPair, type Pair } from "./ApprovalsHome"
import { ForeignCell, ForeignSelect, quietGesture } from "./ForeignRequests"
import { publicHome } from "./foreignState"
import { useOwnRead } from "./ownRead"
import { useFollows } from "./TrustFollow"
import { loadKey, NoteLine } from "./TrustParts"
import { useApprovals, type Note } from "./useApprovals"
import { useForeign } from "./useForeign"
import { maySave, type Mine } from "./useMyAgents"
import { useSettingsSigning, type SettingsSigning } from "./useSettingsSigning"
import { useSignAll } from "./useSignAll"
import { keyState } from "../trust/unsigned"

/** "Sign" and "Discard" below a home's settings (`pair`, null where they stand elsewhere), and beside them what
 * the signing said there. */
export function HomeSign({ pair, notes }: { pair: Pair | null; notes: readonly (Note | null)[] }) {
  return (
    <div className="homes-sign">
      {pair && <div className="approvals-buttons"><SignPair a={pair} /></div>}
      {notes.map((n, i) => <NoteLine key={i} note={n} />)}
    </div>
  )
}

type In = {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null; mine: Mine; open: string | null
  onMe?: (me: Operator) => void
}

/** Which home's "Sign" and "Discard" are shown, and where what the signing said stands: beside the pair that was
 * clicked, in a home that is still open or edited, else in the box. `gate` names the homes whose settings may not
 * be saved now (#1812): their pair's "Sign" stays off. */
function usePair(settings: SettingsSigning, notes: readonly (Note | null)[], open: string | null, editing: string | null,
                gate: (home: string) => boolean | undefined) {
  // the home whose "Sign" was clicked last; null: the box's
  const [at, setAt] = useState<string | null>(null)
  const pairAt = settings.pairAt(open)
  const notesHere = (home: string): boolean => at === home && (open === home || editing === home)

  /** "Sign" and "Discard" below a home's settings, with what the signing said. */
  const pair = (home: string) => {
    const shown = pairAt === home
    if (!shown && !notesHere(home)) return null
    const act: Pair = {
      busy: settings.busy, unsigned: settings.unsigned, discard: settings.discard,
      sign: () => { setAt(home); settings.sign() },
      ...(gate(home) ? { noRight: true } : {}),
    }
    return <HomeSign pair={shown ? act : null} notes={notesHere(home) ? notes : []} />
  }
  return {
    pair, inRow: pairAt !== null,
    /** The signing's notes stand beside a home's pair, not in the box. */
    notesInRow: at !== null && notesHere(at),
    boxed: (go: () => void) => (): void => { setAt(null); go() },
  }
}

/** The key list as one word: a key added or removed judges the records read back anew. */
const keysWord = (view: KeysView | null): string =>
  view === null ? "" : [...view.keys.map((k) => k.credential_id), "-", ...view.removed.map((k) => k.credential_id)].join(" ")

/** The two signed settings of the Manage page, signed approvals and foreign requests, what a home's row and
 * "Edit" show of them, and the signing of what went out without a signature (RT-6.64). `open`: the own home that is
 * open; `isPublic`: of an own home. One "Sign" and "Discard" per home, below its settings, for every change picked
 * there (#1594). */
export function useHomeSettings({ api, me, data, mine, open, onMe }: In) {
  const anchor = me.anchor ?? ""
  const [listed, setListed] = useState("")
  const { read, ...own } = useOwnRead(api, anchor, listed)
  const approvals = useApprovals({ api, me, data, mine: mine.agents, onMe, own: { ...own, side: read.approvals } })
  const foreign = useForeign({ api, me, data, mine: mine.agents, view: approvals.view, onView: approvals.setView, onMe, own: { ...own, side: read.requests } })
  const word = keysWord(approvals.view)
  useEffect(() => { setListed(word) }, [word])
  const keys = keyState(approvals.view, loadKey(anchor)?.cred ?? null)
  const [follows] = useFollows(anchor)
  const reads = read.requests.state === "reading"
  const signAll = useSignAll({ api, reads, me, data, view: approvals.view, keys, follows, foreign, onMe })
  const settings = useSettingsSigning(approvals, foreign, (wanted) => data !== null && quietGesture(foreign, wanted, data))
  // the homes of her own agents: the box's records reach every one of them, so its "Sign" and "Renew"
  // stay off only while none may be written (#1812)
  const agentHomes = [...new Set((mine.agents ?? []).map((a) => a.home))]
  const noBox = mine.trust !== undefined && agentHomes.length > 0
    && agentHomes.every((h) => maySave(mine, h) === false)
  const { pair, boxed, inRow, notesInRow } = usePair(settings, [approvals.note, foreign.note], open,
                                                     approvals.editing, (h) => maySave(mine, h) === false)

  const cells = (home: string, isPublic: boolean | undefined) =>
    <><ApprovalsCell a={approvals} home={home} /><ForeignCell f={foreign} home={home} open={isPublic} /></>
  const selects = (home: string, isPublic: boolean | undefined) => <>
    <ApprovalsSelect a={approvals} home={home} />
    <ForeignSelect f={foreign} home={home} open={isPublic} data={data} />
  </>
  /** The same for a row of another person's home. */
  const memberParts = (home: string) => {
    const parts = memberApprovals(approvals, home)
    const open = publicHome(data, home)
    return {
      ...parts,
      cell: <>{parts.cell}<ForeignCell f={foreign} home={home} open={open} /></>,
      select: <>{parts.select}<ForeignSelect f={foreign} home={home} open={open} data={data} />{pair(home)}</>,
    }
  }
  return {
    approvals: { ...approvals, again: boxed(approvals.again) },
    foreign: { ...foreign, again: boxed(foreign.again) },
    settings: { ...settings, sign: boxed(settings.sign), renew: boxed(settings.renew),
                ...(noBox ? { noRight: true } : {}) },
    signAll, keys, reads,
    inRow, notesInRow, cells, selects, pair, memberParts,
  }
}
