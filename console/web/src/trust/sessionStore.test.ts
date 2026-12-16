import { describe, expect, it } from "vitest"
import { liveSession, type SessionRecord, type SessionStore } from "./sessionStore"

const memory = (): SessionStore & { map: Map<string, SessionRecord> } => {
  const map = new Map<string, SessionRecord>()
  return { map, load: async (a) => map.get(a) ?? null, save: async (a, r) => { map.set(a, r) }, clear: async (a) => { map.delete(a) } }
}
const rec = (exp: number): SessionRecord => ({ pair: {} as CryptoKeyPair, certificate: new Uint8Array(1), exp, id: "x" })

describe("ADR-022 the session key's store", () => {
  it("returns a key while it holds and drops one that runs out within the margin", async () => {
    const s = memory()
    await s.save("ann", rec(1000))
    expect((await liveSession(s, "ann", 900))?.id).toBe("x")
    expect(await liveSession(s, "ann", 950)).toBeNull() // 60 s margin
    expect(s.map.has("ann")).toBe(false)
    expect(await liveSession(s, "bob", 0)).toBeNull()
  })
})
