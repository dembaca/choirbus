// The TypeScript twin of mcp/src/choirbus/signedobj.py (RT-6.52, ADR-022 point 3, ADR-024),
// against the vectors the Python, Go and TypeScript implementations share
// (tests/vectors/signed-approval.json), as mcp/tests/test_signedobj.py runs them.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import {
  type Bytes, ALGS, KINDS, LIFE, SCHEMAS, SignedObjectError, b64u, canonical, checkSignedTimes, checkWindow, deriveCodeKey,
  digest, encode, fromHex, normaliseCode, ownerKeyMac, parse, unb64u, verifyAssertion, verifyEd25519,
  verifyOwnerKeyMac,
} from "./signedobj"

type Case = Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
const VECTORS: Record<string, Case[]> & { about: string } = JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/signed-approval.json", import.meta.url)), "utf8"))
const text = (s: string): Bytes => new TextEncoder().encode(s)

async function ruleOf(run: () => unknown): Promise<string | null> {
  try {
    await run()
    return null
  } catch (e) {
    if (e instanceof SignedObjectError) return e.rule
    throw e
  }
}

describe("base64url", () => {
  for (const c of VECTORS.base64url) {
    it(c.text === "" ? "empty" : c.text, () => {
      if (c.accepted) {
        expect(unb64u(c.text)).toEqual(fromHex(c.hex))
        expect(b64u(fromHex(c.hex))).toBe(c.text)
      } else {
        expect(() => unb64u(c.text)).toThrow(SignedObjectError)
      }
    })
  }
})

describe("canonical bytes", () => {
  for (const c of VECTORS.canonical) {
    it(c.why, () => {
      if (c.accepted) expect(new TextDecoder().decode(canonical(c.value))).toBe(c.bytes)
      else expect(() => canonical(c.value)).toThrow(SignedObjectError)
    })
  }
  it("sorts keys by code point, as Python does, not by UTF-16 unit", () => {
    // U+FF5E is one unit (0xFF5E), U+1F600 is two (0xD83D 0xDE00): by unit the emoji comes first.
    const out = new TextDecoder().decode(canonical({ "\u{1F600}": 1, "～": 2 }))
    expect(out).toBe('{"～":2,"\u{1F600}":1}')
  })
  it("refuses an unpaired surrogate and a float", () => {
    expect(() => canonical({ a: "\uD800" })).toThrow(SignedObjectError)
    expect(() => canonical({ a: 1.5 })).toThrow(SignedObjectError)
  })
})

describe("the objects", () => {
  for (const c of VECTORS.objects) {
    it(`parses and re-encodes to the same bytes: ${c.why}`, async () => {
      const raw = text(c.bytes)
      const [kind, obj] = parse(raw)
      expect(kind).toBe(c.kind)
      expect(obj.kind).toBe(c.kind)
      expect(encode(obj)).toEqual(raw)
      expect(await digest(raw)).toBe(c.digest)
    })
  }
  for (const c of VECTORS.bad_objects) {
    it(`refuses with ${c.rule}: ${c.why}`, () => {
      let rule: string | null = null
      try {
        parse(text(c.raw))
      } catch (e) {
        if (!(e instanceof SignedObjectError)) throw e
        rule = e.rule
      }
      expect(rule).toBe(c.rule)
    })
  }
  it("has a vector for every kind and a schema and a life for each", () => {
    expect(new Set(VECTORS.objects.map((c) => c.kind))).toEqual(new Set(KINDS))
    expect(new Set(Object.keys(SCHEMAS))).toEqual(new Set(KINDS))
    expect(new Set(Object.keys(LIFE))).toEqual(new Set(KINDS))
  })
})

describe("the clock", () => {
  const owner = (): { kind: "owner-key"; iat: number; exp: number } => ({ kind: "owner-key", iat: 1000, exp: 1600 })
  it("refuses an iat in the future, past the skew only", () => {
    checkSignedTimes({ iat: 1060 }, 1000)
    expect(() => checkSignedTimes({ iat: 1061 }, 1000)).toThrow(SignedObjectError)
  })
  it("holds an owner-key to its window", async () => {
    checkWindow(owner(), 1100)
    expect(await ruleOf(() => checkWindow(owner(), 1600))).toBe("expired")
    expect(await ruleOf(() => checkWindow({ ...owner(), exp: 1100 + 600 + 61 }, 1100))).toBe("life")
  })
})

describe("the assertions", () => {
  for (const c of VECTORS.assertions) {
    it(`${c.rule}: ${c.why}`, async () => {
      const rule = await ruleOf(() => verifyAssertion({
        public: unb64u(c.public), alg: c.alg, authenticatorData: unb64u(c.authenticator_data),
        clientDataJSON: unb64u(c.client_data_json), signature: unb64u(c.signature),
        challengeBytes: unb64u(c.challenge_bytes), rpId: c.rp_id, origin: c.origin,
      }))
      expect(rule ?? "ok").toBe(c.rule)
    })
  }
  it("covers each algorithm", () => {
    expect(new Set(VECTORS.assertions.filter((c) => c.rule === "ok").map((c) => c.alg))).toEqual(new Set(ALGS))
  })
})

describe("the code key and the owner-key MAC", () => {
  for (const c of VECTORS.code_key) {
    it(`derives the vector's key: ${c.normalised}`, async () => {
      expect(c.argon2id).toEqual({ iterations: 3, memory_kib: 65536, lanes: 1, length: 32 })
      expect(normaliseCode(c.code, 26)).toBe(c.normalised)
      const { seed, pub } = await deriveCodeKey(c.code, unb64u(c.salt))
      expect([b64u(seed), b64u(pub)]).toEqual([c.seed, c.public])
    }, 60_000)
  }
  it("needs the whole code and a salt of its length", async () => {
    for (const bad of ["ABC", `${"A".repeat(25)}1`, "A".repeat(27), ""]) {
      expect(await ruleOf(() => deriveCodeKey(bad, new Uint8Array(16)))).toBe("code")
    }
    expect(await ruleOf(() => deriveCodeKey("A".repeat(26), new Uint8Array(15)))).toBe("salt")
  })
  for (const c of VECTORS.ed25519) {
    it(`code key signature, ${c.accepted ? "accepted" : "refused"}: ${c.why}`, async () => {
      const rule = await ruleOf(() => verifyEd25519(unb64u(c.public), unb64u(c.message), unb64u(c.signature)))
      expect(rule).toBe(c.accepted ? null : "signature")
    })
  }
  for (const c of VECTORS.mac) {
    it(`owner-key MAC, ${c.accepted ? "accepted" : "refused"}: ${c.why}`, async () => {
      const rule = await ruleOf(() => verifyOwnerKeyMac(c.code, unb64u(c.message), unb64u(c.mac)))
      expect(rule).toBe(c.accepted ? null : "mac")
    })
  }
  it("takes an owner code of sixteen characters only", async () => {
    expect(await ruleOf(() => ownerKeyMac("A".repeat(26), text("x")))).toBe("code")
  })
})

describe("what the review of #961 found (names of Object, holes, the browser's limits)", () => {
  const body = { exp: 1800000600, iat: 1800000000, nonce: "AAECAwQFBgcICQoLDA0ODw", signer: "hu:ann", signer_key: "Y3JlZC1FZERTQQ" }
  it("knows no kind and no key by an Object name", async () => {
    for (const kind of ["constructor", "toString", "__proto__", "hasOwnProperty"]) {
      expect(await ruleOf(() => encode({ v: 1, kind, ...body }))).toBe("kind")
    }
    for (const extra of ["constructor", "toString", "hasOwnProperty"]) {
      expect(await ruleOf(() => encode({ v: 1, kind: "withdrawal", ...body, [extra]: 1 }))).toBe("schema")
    }
  })
  it("writes a key named __proto__ as data, never as a prototype", () => {
    const o = JSON.parse('{"__proto__":1,"a":2}')
    expect(new TextDecoder().decode(canonical(o))).toBe('{"__proto__":1,"a":2}')
  })
  it("reads the object once: a getter that changes its value cannot make the check and the bytes differ", () => {
    // `signer` is a valid name on its first read and a different one after: encode must check
    // and write the same value, so the bytes carry the first read, never a second.
    let reads = 0
    const obj = { v: 1, kind: "withdrawal", ...body }
    Object.defineProperty(obj, "signer", { enumerable: true, get: () => (++reads === 1 ? "hu:ann" : "hu:eve") })
    const out = new TextDecoder().decode(encode(obj))
    expect(out).toContain('"signer":"hu:ann"')
    expect(out).not.toContain("hu:eve")
    expect(reads).toBe(1)
  })
  it("reads a list element once too", () => {
    let reads = 0
    const list: unknown[] = []
    Object.defineProperty(list, 0, { enumerable: true, get: () => (++reads === 1 ? "a" : "b") })
    expect(new TextDecoder().decode(canonical(list))).toBe('["a"]')
    expect(reads).toBe(1)
  })
  it("takes only hole-free lists and plain objects", async () => {
    // eslint-disable-next-line no-sparse-arrays
    expect(await ruleOf(() => canonical([, "a"]))).toBe("encoding")
    expect(await ruleOf(() => canonical(new Uint8Array(2)))).toBe("encoding")
    expect(await ruleOf(() => canonical(new Date(0)))).toBe("encoding")
    expect(await ruleOf(() => canonical(new Map()))).toBe("encoding")
  })
  it("names a browser without Ed25519 `unsupported`, not a raw exception", async () => {
    const real = crypto.subtle.importKey.bind(crypto.subtle)
    crypto.subtle.importKey = (() => Promise.reject(new DOMException("no", "NotSupportedError"))) as typeof crypto.subtle.importKey
    try {
      expect(await ruleOf(() => deriveCodeKey("ABCD-EFGH-IJKL-MNOP-QRST-UVWX-YZ", new Uint8Array(16)))).toBe("unsupported")
    } finally {
      crypto.subtle.importKey = real
    }
  })
})
