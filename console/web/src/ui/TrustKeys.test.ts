import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { keyTargets, loadKey, loadMember, recordAcceptance, saveKey, signerKeyFor, type StoredKey } from "./TrustParts"

const key = (cred: string): StoredKey => ({ cred, pub: "p", alg: "ES256", label: cred })

beforeEach(() => {
  const mem = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => { mem.set(k, v) },
    removeItem: (k: string) => { mem.delete(k) },
  })
})
afterEach(() => { vi.unstubAllGlobals() })

describe("RT-6.52 step 10c: which key signs and where a new key goes", () => {
  it("accepting an invitation leaves the owner's stored key alone and keeps its own as the member record", () => {
    saveKey("ann", key("owner-key"))
    recordAcceptance("ann", "web", key("accepted-key"))
    expect(loadKey("ann")?.cred).toBe("owner-key")
    expect(loadMember("web", "ann")).toEqual({ anchor: "ann", cred: "accepted-key" })
  })

  it("signs a new key in with the key of the target's side", () => {
    saveKey("ann", key("owner-key"))
    recordAcceptance("ann", "web", key("accepted-key"))
    expect(signerKeyFor({ home: "mine", side: "owner" }, "ann")).toBe("owner-key")
    expect(signerKeyFor({ home: "web", side: "in" }, "ann")).toBe("accepted-key")
    expect(signerKeyFor({ home: "other", side: "in" }, "ann")).toBeNull() // accepted nowhere in this browser
    expect(signerKeyFor(undefined, "ann")).toBeNull()
  })

  it("sends a new key on the owner side for an owned home, on the in side for a member home only", () => {
    expect(keyTargets(["mine", "both"], ["web", "both"])).toEqual([
      { home: "mine", side: "owner" }, { home: "both", side: "owner" }, { home: "web", side: "in" },
    ])
    expect(keyTargets([], ["web"])).toEqual([{ home: "web", side: "in" }])
  })
})
