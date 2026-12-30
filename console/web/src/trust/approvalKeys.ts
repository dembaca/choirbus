// Which passkeys count for approvals, as far as the person's own key list says it (#1768, RT-6.55 step 7): the person's
// first one, and every further one a `key-added` brought in. A first key after all were removed counts for following
// only, and so does every key signed in after it. Each host remembers its keys itself, so it may count fewer.
import type { KeysView, PersonKey } from "../api/types"

export function approvalKeys({ keys, removed }: Pick<KeysView, "keys"> & Partial<Pick<KeysView, "removed">>): PersonKey[] {
  // a key without a `key-added` came onto an empty list: after a removal it began the list anew
  const anew = keys.some((k) => !k.key_added && (removed ?? []).some((r) => r.at <= k.added))
  return anew ? [] : keys.filter((k, i) => i === 0 || Boolean(k.key_added))
}
