import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { loadAdded, loadKey, markSent, recordAdded, saveKey, sender, type StoredKey } from "./TrustParts"
import type { ConsoleApi, TrustSend } from "../api/types"

const key = (cred: string): StoredKey => ({ cred, pub: "p", alg: "ES256", label: cred })
let mem: Map<string, string>

beforeEach(() => {
  mem = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => { mem.set(k, v) },
    removeItem: (k: string) => { mem.delete(k) },
  })
})
afterEach(() => { vi.unstubAllGlobals() })

describe("RT-6.52 step 10c: the person's own keys in this browser", () => {
  it("keeps the one key that signs, per anchor", () => {
    saveKey("ann", key("owner-key"))
    expect(loadKey("ann")?.cred).toBe("owner-key")
    expect(loadKey("bob")).toBeNull()
  })

  it("keeps the keys this browser signed in per home, and marks one once its removal is sent", () => {
    expect(loadAdded("ann", "a")).toEqual([])
    recordAdded("ann", "a", { cred: "cGhvbmU", label: "phone" })
    recordAdded("ann", "b", { cred: "cGhvbmU", label: "phone at b" })
    recordAdded("ann", "a", { cred: "a2V5", label: "key" })
    recordAdded("ann", "a", { cred: "cGhvbmU", label: "phone 2" }) // the same id at the same home replaces
    expect(loadAdded("ann", "a").map((k) => k.label)).toEqual(["key", "phone 2"])
    expect(loadAdded("ann", "b").map((k) => k.label)).toEqual(["phone at b"]) // not offered at the other home
    expect(loadAdded("bob", "a")).toEqual([])
    markSent("ann", "a", "a2V5")
    expect(loadAdded("ann", "a").find((k) => k.cred === "a2V5")?.sent).toBe(true)
    expect(loadAdded("ann", "b")[0]?.sent).toBeUndefined() // one home's send marks no other
    mem.set("cb.trust.added.ann", "not json")
    expect(loadAdded("ann", "a")).toEqual([])
  })

  it("reads a record of 0.122.0 for the person's own host and leaves out one made as an invited person", () => {
    mem.set("cb.trust.added.ann", JSON.stringify([
      { cred: "b3du", label: "mine", home: "a", side: "owner" },
      { cred: "aW4", label: "at another person's host", home: "a", side: "in" },
      { cred: "bmV3", label: "new", home: "a" }]))
    expect(loadAdded("ann", "a").map((k) => k.label)).toEqual(["mine", "new"])
  })

  it("sends the home and the envelope, and no side", async () => {
    const sent: TrustSend[] = []
    const api = { trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi
    await sender(api)("a", new TextEncoder().encode("{}"))
    expect(sent).toEqual([{ home: "a", envelope: "{}" }])
  })
})
