// RT-6.55 step 7: which passkeys count for approvals, as far as the person's own key list says it (#1768).
import { describe, expect, it } from "vitest"
import type { PersonKey } from "../api/types"
import { approvalKeys } from "./approvalKeys"
import { envelope } from "./build"
import { b64u } from "./signedobj"

const id = (name: string): string => b64u(new TextEncoder().encode(name))
const PROOF = { authenticator_data: "AA", client_data_json: "AA", signature: "AA" }
const signedIn = (name: string, by: string): string => b64u(envelope({
  v: 1, kind: "key-added", signer: "ann", signer_key: id(by), iat: 10, exp: 20, nonce: b64u(new Uint8Array(16)),
  key: { cred: id(name), pub: "cHVi", alg: "ES256", label: name },
}, { assertion: PROOF, new_key_assertion: PROOF }))
const key = (name: string, added: number, by?: string): PersonKey =>
  ({ credential_id: id(name), alg: "ES256", public_key: "cHVi", label: name, added, ...(by ? { key_added: signedIn(name, by) } : {}) })
const tiers = (keys: PersonKey[], { removed = [], gone }: { removed?: [string, number][]; gone?: string } = {}): string[] => {
  const { sure, maybe } = approvalKeys({ keys, removed: removed.map(([name, at]) => ({ credential_id: id(name), at })) }, gone && id(gone))
  return [sure, maybe].map((of) => of.map((k) => k.label).join())
}

describe("RT-6.55 the passkeys that count for approvals (#1768)", () => {
  const A = key("a", 1), B = key("b", 2, "a"), C = key("c", 3, "b")

  it("are the first one and those signed in over listed keys, back to it", () => {
    expect(tiers([A, B, C])).toEqual(["a,b,c", ""])
    expect(tiers([A, key("x", 2)])).toEqual(["a", ""])
    expect(tiers([])).toEqual(["", ""])
    expect(tiers([A, key("x", 2)], { gone: "a" })).toEqual(["", ""]) // not the first one because that goes
    expect(tiers([A, C], { removed: [["b", 5]] })).toEqual(["a", "c"])
  })
  it("may count where a signer on the way is gone, judged as if the key that goes were gone", () => {
    expect(tiers([A, B, C], { gone: "c" })).toEqual(["a,b", ""])
    expect(tiers([A, B, C], { gone: "b" })).toEqual(["a", "c"])
    expect(tiers([A, B, C], { gone: "a" })).toEqual(["", "b,c"])
    expect(tiers([B], { removed: [["a", 5]] })).toEqual(["", "b"]) // a first key once replaced by another
  })
  it("may count, never more, where the signer cannot be read, names another key or runs in a ring", () => {
    expect(tiers([A, { ...B, key_added: "AAAA" }])).toEqual(["a", "b"])
    expect(tiers([A, { ...B, key_added: C.key_added }])).toEqual(["a", "b"])
    expect(tiers([A, { ...key("d", 4), key_added: signedIn("b", "a") }])).toEqual(["a", "d"])
    expect(tiers([A, key("d", 4, "e"), key("e", 5, "d")])).toEqual(["a", "d,e"])
  })
  it("a list begun anew stays recognised, also once its own first key is gone", () => {
    const N = key("n", 9), M = key("m", 10, "n"), removed: [string, number][] = [["a", 5]]
    expect(tiers([N, M], { removed })).toEqual(["", ""])
    expect(tiers([N, M], { removed, gone: "n" })).toEqual(["", "m"])
    expect(tiers([M], { removed: [["a", 5], ["n", 12]] })).toEqual(["", "m"])
    expect(tiers([A], { removed: [["b", 5]] })).toEqual(["a", ""]) // removed after the first key came
  })
})
