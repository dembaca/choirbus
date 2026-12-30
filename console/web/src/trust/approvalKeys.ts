// Which passkeys count for approvals, as far as the person's own key list says it (#1768, RT-6.55 step 7): the person's
// first one, and every further one that a counting key signed in with a `key-added`. A key whose signer is
// gone may count on fewer hosts: each remembers the person's keys itself.
import type { KeysView, PersonKey } from "../api/types"
import { parseEnvelope } from "./envelope"
import { unb64u } from "./signedobj"

/** `sure`: signed in over listed keys only, back to the first one. `maybe`: signed in, but a signer on the way is gone
 * or cannot be read. A key that is in neither counts for following only, as does one that such a key signed in. */
export interface ApprovalKeys { sure: PersonKey[]; maybe: PersonKey[] }

/** The credential id of the key that signed `k` in, null where that cannot be read. */
function signerOf(k: PersonKey): string | null {
  try {
    const { kind, obj } = parseEnvelope(unb64u(k.key_added))
    const { signer_key, key } = obj as unknown as { signer_key: string; key: { cred: string } }
    return kind === "key-added" && key.cred === k.credential_id ? signer_key : null
  } catch { return null }
}

/** The person's keys by how surely they count, once `gone` is off the list too. */
export function approvalKeys({ keys, removed = [] }: Pick<KeysView, "keys"> & Partial<Pick<KeysView, "removed">>, gone?: string): ApprovalKeys {
  const left = keys.filter((k) => k.credential_id !== gone)
  // a key without a `key-added` came onto an empty list: after a removal it began the list anew
  const isFirst = (k: PersonKey): boolean => k === keys[0] && !removed.some((r) => r.at <= k.added)
  const tier = (k: PersonKey, seen: PersonKey[]): keyof ApprovalKeys | "none" => {
    if (!k.key_added) return isFirst(k) ? "sure" : "none"
    const id = signerOf(k), by = left.find((l) => l.credential_id === id)
    return by === undefined || seen.includes(by) ? "maybe" : tier(by, [...seen, by])
  }
  const of = (t: keyof ApprovalKeys): PersonKey[] => left.filter((k) => tier(k, [k]) === t)
  return { sure: of("sure"), maybe: of("maybe") }
}
