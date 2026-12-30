// Which passkeys count for approvals, as far as the person's own key list says it (#1768, RT-6.55 step 7): the person's
// first one, and every further one that a counting key signed in with a `key-added`. A key whose signer is
// gone may count on fewer hosts: each remembers the person's keys itself.
import type { KeysView, PersonKey } from "../api/types"
import { parseEnvelope } from "./envelope"
import { unb64u } from "./signedobj"

/** `sure`: signed in over listed keys only, back to the first one. `maybe`: signed in, but a signer on the way is gone,
 * goes now or cannot be read. A key that is in neither counts for following only, as does one that such a key signed
 * in, also once that one goes. */
export interface ApprovalKeys { sure: PersonKey[]; maybe: PersonKey[] }

/** The credential id of the key that signed `k` in, null where that cannot be read. */
function signerOf(k: PersonKey): string | null {
  try {
    const { kind, obj } = parseEnvelope(unb64u(k.key_added))
    const { signer_key, key } = obj as unknown as { signer_key: string; key: { cred: string } }
    return kind === "key-added" && key.cred === k.credential_id ? signer_key : null
  } catch { return null }
}

type View = Pick<KeysView, "keys"> & Partial<Pick<KeysView, "removed">>
/** `through`: the way back to the first key ends at the key that goes now; `broken`: at one that is gone already, or
 * that cannot be read. */
type Tier = "sure" | "through" | "broken" | "none"

/** How surely each listed key counts, once `gone` is off the list too. */
function tiers({ keys, removed = [] }: View, gone?: string): { k: PersonKey; tier: Tier }[] {
  // a key without a `key-added` came onto an empty list: after a removal it began the list anew
  const isFirst = (k: PersonKey): boolean => k === keys[0] && !removed.some((r) => r.at <= k.added)
  const tier = (k: PersonKey, seen: PersonKey[]): Tier => {
    if (!k.key_added) return isFirst(k) ? "sure" : "none"
    const id = signerOf(k), by = keys.find((l) => l.credential_id === id)
    if (by === undefined || seen.includes(by)) return "broken"
    const its = tier(by, [...seen, by])
    // no key counts more surely because its signer goes
    return id === gone && its !== "none" ? "through" : its
  }
  return keys.filter((k) => k.credential_id !== gone).map((k) => ({ k, tier: tier(k, [k]) }))
}

/** The person's keys by how surely they count, once `gone` is off the list too. */
export function approvalKeys(view: View, gone?: string): ApprovalKeys {
  const all = tiers(view, gone), of = (...t: Tier[]): PersonKey[] => all.filter((a) => t.includes(a.tier)).map((a) => a.k)
  return { sure: of("sure"), maybe: of("through", "broken") }
}

/** The keys that some hosts may not count once `gone` is off the list: each one it signed in, over others too, and,
 * where none counts for sure any more, every one that may count. Left out is a key that counts for sure until then and
 * that every agent of the person's logged in after (`logins`, the last login of each; null where they were not read):
 * their hosts saw it while its signers were still listed. */
export function doubtedWithout(view: View, gone: string, logins: readonly number[] | null): PersonKey[] {
  const after = tiers(view, gone), none = !after.some((a) => a.tier === "sure"), before = approvalKeys(view).sure
  const seen = (k: PersonKey): boolean => before.includes(k) && logins !== null && logins.length > 0 && logins.every((at) => at > k.added)
  return after.filter(({ k, tier }) => (tier === "through" && !seen(k)) || (tier === "broken" && none)).map((a) => a.k)
}
