// RT-6.55 step 7: which passkeys count for approvals, as far as the person's own key list says it (#1768).
import { describe, expect, it } from "vitest"
import type { PersonKey } from "../api/types"
import { approvalKeys, doubtedWithout } from "./approvalKeys"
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
  it("may count where a signer on the way is gone or goes now", () => {
    expect(tiers([A, B, C], { gone: "c" })).toEqual(["a,b", ""])
    expect(tiers([A, B, C], { gone: "b" })).toEqual(["a", "c"])
    expect(tiers([A, B, C], { gone: "a" })).toEqual(["", "b,c"])
    expect(tiers([A, B], { gone: "a" })).toEqual(["", "b"])
    expect(tiers([B], { removed: [["a", 5]] })).toEqual(["", "b"]) // a first key once replaced by another
  })
  it("may count, never more, where the signer cannot be read, names another key or runs in a ring", () => {
    expect(tiers([A, { ...B, key_added: "AAAA" }])).toEqual(["a", "b"])
    expect(tiers([A, { ...B, key_added: C.key_added }])).toEqual(["a", "b"])
    expect(tiers([A, { ...key("d", 4), key_added: signedIn("b", "a") }])).toEqual(["a", "d"])
    expect(tiers([A, key("d", 4, "e"), key("e", 5, "d")])).toEqual(["a", "d,e"])
  })
  it("a list begun anew stays recognised, and no key counts more surely because its signer goes", () => {
    const N = key("n", 9), M = key("m", 10, "n"), removed: [string, number][] = [["a", 5]]
    expect(tiers([N, M], { removed })).toEqual(["", ""])
    expect(tiers([N, M], { removed, gone: "n" })).toEqual(["", ""])
    expect(tiers([N, M, key("o", 11, "m")], { removed, gone: "m" })).toEqual(["", ""])
    expect(tiers([M], { removed: [["a", 5], ["n", 12]] })).toEqual(["", "m"])
    expect(tiers([A], { removed: [["b", 5]] })).toEqual(["a", ""]) // removed after the first key came
  })

  const doubted = (keys: PersonKey[], gone: string, removed: [string, number][] = []): string =>
    doubtedWithout({ keys, removed: removed.map(([name, at]) => ({ credential_id: id(name), at })) }, id(gone)).map((k) => k.label).join()
  it("some hosts may not count each one whose way back leads over the key that goes, also with a sure one left", () => {
    expect(doubted([A, B, C], "b")).toBe("c")
    expect(doubted([A, B, C, key("d", 4, "c")], "b")).toBe("c,d")
    expect(doubted([A, B, C], "a")).toBe("b,c")
    expect(doubted([A, B, C], "c")).toBe("")
    // also where another signer went earlier, or cannot be read
    expect(doubted([A, C, key("d", 4, "c")], "c", [["b", 5]])).toBe("d")
    expect(doubted([A, { ...B, key_added: "AAAA" }, C], "b")).toBe("c")
    expect(doubted([key("n", 9), key("m", 10, "n")], "n", [["a", 5]])).toBe("") // counts nowhere for sure
    // broken before: named where no key is sure any more, and not where one is
    expect(doubted([A, C, key("x", 5, "a")], "a", [["b", 5]])).toBe("c,x")
    expect(doubted([A, C, key("x", 5, "a")], "x", [["b", 5]])).toBe("")
  })
})
