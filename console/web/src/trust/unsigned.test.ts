import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { afterEach, describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({ sign: vi.fn(async () => { throw new Error("no gesture is due") }) }))

import type { KeysView } from "../api/types"
import { followEnvelope, foreignRequestsEnvelope, text } from "./build"
import { sign } from "./passkey"
import { SignedObjectError, unb64u, type Bytes, type Json } from "./signedobj"
import {
  checkUnsigned, firstKeyCame, KEYS_UNREAD, keyState, NEEDS_KEY, parseUnsigned, stillNever, UNSIGNED, unsignedMark,
  type KeyState, type SignerKey,
} from "./unsigned"

type Obj = Record<string, Json> & { kind: string; signer: string; iat: number; until: number; nonce: string }
const vectors = JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/unsigned-settings.json", import.meta.url)), "utf8")) as {
  good: { why: string; object: Obj; envelope: string }[]; bad: { why: string; envelope: string }[]; signed: string
}
const bytes = (envelope: string): Bytes => new TextEncoder().encode(envelope)

/** The page's own builder over what a vector's record says. */
function built(o: Obj): Promise<Bytes> {
  const by = { signer: o.signer, signerKey: UNSIGNED as SignerKey, now: o.iat, until: o.until, rp: "console.example" }
  if (o.kind === "foreign-requests") return foreignRequestsEnvelope({ ...by, default: String(o.default), homes: o.homes as never })
  return followEnvelope({
    ...by, home: String(o.home), persons: o.persons as string[], anyOwner: o.owner === "any",
    sandboxed: o.sandboxed === "yes", repo: String(o.repo), hosts: o.hosts as string[],
  })
}

const KEY = { credential_id: "b2xk", alg: "ES256" as const, public_key: "cHVi", label: "laptop", added: 1 }
const GONE = { credential_id: "Z29uZQ", at: 1 }
const view = (keys = 0, removed = 0): KeysView =>
  ({ rp_id: "", origin: "", keys: Array.from({ length: keys }, () => KEY), removed: Array.from({ length: removed }, () => GONE) })

afterEach(() => { vi.restoreAllMocks() })

describe("RT-6.64 a setting without a signature: the form the host takes (tests/vectors/unsigned-settings.json)", () => {
  it.each(vectors.good)("the page writes the vector byte for byte, without a gesture: $why", async ({ object, envelope }) => {
    vi.spyOn(crypto, "getRandomValues").mockImplementation((into) => { (into as Uint8Array).set(unb64u(object.nonce)); return into })
    expect(text(await built(object))).toBe(envelope)
    expect(sign).not.toHaveBeenCalled()
    expect(parseUnsigned(bytes(envelope))).toEqual([object.kind, object])
  })

  it.each([...vectors.bad, { why: "a signed one", envelope: vectors.signed }])("refuses $why", ({ envelope }) => {
    expect(() => parseUnsigned(bytes(envelope))).toThrow(SignedObjectError)
  })

  it("takes an empty text for no key's place, so a missing key never sends unsigned", async () => {
    const { object } = vectors.good[0]
    const by = { signer: "ann", signerKey: "", now: object.iat, until: object.until, rp: "console.example" }
    await expect(foreignRequestsEnvelope({ ...by, default: "nobody", homes: [] })).rejects.toThrow(SignedObjectError)
    expect(sign).not.toHaveBeenCalled()
  })

  it("is for the two kinds only", () => {
    const { object } = vectors.good[0]
    for (const kind of ["chat-approvals", "key-added", "permission-verdict", "approval"]) {
      expect(() => { checkUnsigned({ ...object, kind }) }, kind).toThrow("only a person's own settings")
    }
  })
})

describe("RT-6.64 when the page may send one", () => {
  it.each<[string, Parameters<typeof keyState>[0], string | null, KeyState]>([
    ["no key and none removed", view(), null, "never"],
    ["a key", view(1), null, "key"],
    ["a key, after another was removed", view(1, 1), null, "key"],
    ["a removed key", view(0, 1), null, "gone"],
    ["a passkey this browser made for a host before 0.130.0", view(), "b2xk", "gone"],
    ["a list that says nothing of removed keys", { keys: [] }, null, "gone"],
    ["no list", null, null, "unread"],
  ])("%s", (_why, list, stored, state) => { expect(keyState(list, stored)).toBe(state) })

  it("asks the key list once more before it goes out, and stops at anything but never", async () => {
    await expect(stillNever({ keysList: async () => view() }, null)).resolves.toBeUndefined()
    await expect(stillNever({ keysList: async () => view(1) }, null)).rejects.toThrow(NEEDS_KEY)
    await expect(stillNever({ keysList: async () => view(0, 1) }, null)).rejects.toThrow(NEEDS_KEY)
    await expect(stillNever({ keysList: async () => { throw new Error("down") } }, null)).rejects.toThrow(KEYS_UNREAD)
  })

  it("marks it grey before the first passkey and orange once one can sign it", () => {
    expect((["never", "gone", "unread", "key"] as const).map((k) => unsignedMark(true, k))).toEqual(["set", "set", "set", "due"])
    expect(unsignedMark(undefined, "key")).toBeNull()
  })

  it("knows the first passkey by a list that was read before, not by a page that is opened", () => {
    expect(firstKeyCame("never", "key")).toBe(true)
    expect(firstKeyCame("gone", "key")).toBe(true)
    expect([firstKeyCame("unread", "key"), firstKeyCame("key", "key"), firstKeyCame("never", "unread")]).toEqual([false, false, false])
  })
})
