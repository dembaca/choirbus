// For tests: what the Manage page's settings take of a reading (ownRead.ts).
import type { Own } from "./ownRead"
import { NONE_FOUND, type Side } from "./standing"

export const ownOf = (side: Side): Own => ({ side, turn: 0, later: false, again: () => {} })
/** Everything came, and no record of the person's. */
export const ownFound: Own = ownOf(NONE_FOUND)
