import type { ConsoleApi, HomesAnswer, MyAgent, Operator } from "../api/types"
import { ApprovalsCell, ApprovalsSelect, memberApprovals } from "./ApprovalsHome"
import { ForeignCell, ForeignSelect } from "./ForeignRequests"
import { useFollows } from "./TrustFollow"
import { loadKey } from "./TrustParts"
import { useApprovals } from "./useApprovals"
import { useForeign } from "./useForeign"
import { useSettingsSigning } from "./useSettingsSigning"
import { useSignAll } from "./useSignAll"
import { keyState } from "../trust/unsigned"

type In = { api: ConsoleApi; me: Operator; data: HomesAnswer | null; mine: MyAgent[] | null | undefined; open: string | null }

/** The two signed settings of the Manage page, signed approvals and foreign requests, what a home's row and
 * "Edit" show of them, and the signing of what went out without a signature (RT-6.64). `open`: the own home that is open; `isPublic`: of an own home. */
export function useHomeSettings({ api, me, data, mine, open }: In) {
  const approvals = useApprovals({ api, me, data, mine })
  const foreign = useForeign({ api, me, data, mine, view: approvals.view, onView: approvals.setView })
  const anchor = me.anchor ?? ""
  const keys = keyState(approvals.view, loadKey(anchor)?.cred ?? null)
  const [follows] = useFollows(anchor)
  const signAll = useSignAll({ api, me, data, view: approvals.view, keys, follows, foreign })
  const settings = useSettingsSigning(approvals, foreign)
  const pairAt = settings.pairAt(open)
  // a home's forms hold the pair beside the selector that changed there, the signed approvals' first
  const approvalsPair = (home: string): boolean => pairAt === home && approvals.pairAt(home) === home
  const foreignPair = (home: string) => pairAt === home && !approvalsPair(home) ? settings : null

  const cells = (home: string, isPublic: boolean | undefined) =>
    <><ApprovalsCell a={approvals} home={home} /><ForeignCell f={foreign} home={home} open={isPublic} /></>
  const selects = (home: string, isPublic: boolean | undefined) => <>
    <ApprovalsSelect a={approvals} home={home} pair={approvalsPair(home)} act={settings} />
    <ForeignSelect f={foreign} home={home} open={isPublic} data={data} pair={foreignPair(home)} />
  </>
  /** The same for a row of another person's home. */
  const memberParts = (home: string) => {
    const parts = memberApprovals(approvals, home, approvalsPair(home), settings)
    return {
      ...parts,
      cell: <>{parts.cell}<ForeignCell f={foreign} home={home} /></>,
      select: <>{parts.select}<ForeignSelect f={foreign} home={home} data={data} pair={foreignPair(home)} /></>,
    }
  }
  return { approvals, foreign, settings, signAll, keys, inRow: pairAt !== null, cells, selects, memberParts }
}
