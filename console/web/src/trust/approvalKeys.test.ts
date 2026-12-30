// RT-6.55 step 7: which passkeys count for approvals, as far as the person's own key list says it (#1768).
import { describe, expect, it } from "vitest"
import type { PersonKey } from "../api/types"
import { approvalKeys } from "./approvalKeys"

const key = (id: string, added: number, by?: string): PersonKey =>
  ({ credential_id: id, alg: "ES256", public_key: "AA", label: id, added, ...(by ? { key_added: by } : {}) })
const ids = (keys: PersonKey[], removed: { credential_id: string; at: number }[] = []): string[] =>
  approvalKeys({ keys, removed }).map((k) => k.credential_id)

describe("RT-6.55 the passkeys that count for approvals (#1768)", () => {
  it("are the first one and those signed in", () => {
    expect(ids([key("a", 1), key("b", 2, "x"), key("c", 3)])).toEqual(["a", "b"])
    expect(ids([])).toEqual([])
  })
  it("a signed-in key goes on counting after the first one was removed", () => {
    expect(ids([key("b", 2, "x")], [{ credential_id: "a", at: 5 }])).toEqual(["b"])
    expect(ids([key("a", 1)], [{ credential_id: "b", at: 5 }])).toEqual(["a"])
  })
  it("none counts on a list begun anew, those signed in since neither", () => {
    expect(ids([key("n", 9), key("m", 10, "x")], [{ credential_id: "a", at: 5 }])).toEqual([])
  })
})
