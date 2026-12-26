import type { Unsigned } from "../trust/unsigned"
import { SignIcon } from "./icons"

/** "not signed" beside a setting of the person's own (RT-6.64): grey while they never had a passkey, orange once one
 * can sign it. `count`: of how many settings, where it stands for all of them. */
export function NotSigned({ mark, count }: { mark: Unsigned | null; count?: number }) {
  if (mark === null) return null
  return (
    <span className={mark === "due" ? "unsigned unsigned--due" : "unsigned"}>
      <SignIcon signed={false} />{count === undefined ? "not signed" : `${count} not signed`}
    </span>
  )
}
