// The TypeScript twin of mcp/src/choirbus/signedobj.py (RT-6.52, ADR-022 point 3, ADR-024),
// against the vectors the Python, Go and TypeScript implementations share
// (tests/vectors/signed-approval.json), as mcp/tests/test_signedobj.py runs them.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import {
  type Bytes, type ChatApprovals, type ForeignRequests, ALGS, FOREIGN_LEVELS, OPTIONAL, PARTNERS, PATTERNS, REVIEWERS, TERM_MAX, foreignRequestLevel, normalAnchor, APPROVAL_LEVELS, KINDS, LIFE, SCHEMAS, SignedObjectError, b64u, canonical, chatApprovalLevel, checkSignedTimes, checkWindow,
  digest, encode, fromHex, ownerKeyMac, parse, unb64u, verifyAssertion, verifyOwnerKeyMac,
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
  it("knows the three kinds of a person's own key and the follow record, and none that invited another person", () => {
    expect([...KINDS].sort()).toEqual(["chat-approvals", "follow", "foreign-requests", "key-added", "key-removed", "mandate", "owner-key", "pattern"])
    const gone = VECTORS.bad_objects.filter((c) => String(c.why).endsWith("no kind since 0.123.0"))
    expect(gone).toHaveLength(5)
    for (const c of gone) expect(() => parse(text(c.raw))).toThrow(/kind/)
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

describe("the owner-key MAC", () => {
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
  const body = { exp: 1800000600, iat: 1800000000, nonce: "AAECAwQFBgcICQoLDA0ODw", signer: "hu:ann", signer_key: "Y3JlZC1FZERTQQ", target: "Y3JlZC1SUzI1Ng" }
  it("knows no kind and no key by an Object name", async () => {
    for (const kind of ["constructor", "toString", "__proto__", "hasOwnProperty"]) {
      expect(await ruleOf(() => encode({ v: 1, kind, ...body }))).toBe("kind")
    }
    for (const extra of ["constructor", "toString", "hasOwnProperty"]) {
      expect(await ruleOf(() => encode({ v: 1, kind: "key-removed", ...body, [extra]: 1 }))).toBe("schema")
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
    const obj = { v: 1, kind: "key-removed", ...body }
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
})

describe("the level a chat-approvals record gives a home (#1379)", () => {
  for (const c of VECTORS.approval_levels) {
    it(c.why, () => {
      const [kind, obj] = parse(text(c.bytes))
      expect(kind).toBe("chat-approvals")
      expect(chatApprovalLevel(obj as unknown as ChatApprovals, c.home)).toBe(c.level)
    })
  }
  it("the vectors give every level", () => {
    expect(new Set(VECTORS.approval_levels.map((c) => c.level))).toEqual(new Set(APPROVAL_LEVELS))
  })
})

describe("the level and the people a foreign-requests record gives a home (ADR-045, #1495)", () => {
  for (const c of VECTORS.foreign_levels) {
    it(c.why, () => {
      const [kind, obj] = parse(text(c.bytes))
      expect(kind).toBe("foreign-requests")
      expect(foreignRequestLevel(obj as unknown as ForeignRequests, c.home)).toEqual([c.level, c.people])
    })
  }
  it("the vectors give every level", () => {
    const got = new Set(VECTORS.foreign_levels.map((c) => c.level))
    for (const level of FOREIGN_LEVELS) expect(got.has(level)).toBe(true)
  })
})

describe("one spelling of a person's anchor (ADR-045, #1495; tests/vectors/foreign-requests.json)", () => {
  const MARKS = JSON.parse(readFileSync(
    fileURLToPath(new URL("../../../../tests/vectors/foreign-requests.json", import.meta.url)), "utf8")) as { anchors: Case[] }
  for (const c of MARKS.anchors) {
    it(c.why, () => expect(normalAnchor(c.given)).toBe(c.anchor))
  }
})

describe("the pattern record (ADR-026 point 3, #807)", () => {
  it("names exactly coordinator and ad-hoc, the partner allowed or none, and the vectors hold each", () => {
    expect([...PATTERNS]).toEqual(["coordinator", "ad-hoc"])
    expect([...PARTNERS]).toEqual(["allowed", "none"])
    const good = VECTORS.objects.filter((c) => c.kind === "pattern").map((c) => JSON.parse(String(c.bytes)))
    expect(new Set(good.map((o) => o.pattern))).toEqual(new Set(PATTERNS))
    expect(new Set(good.map((o) => o.partners))).toEqual(new Set(PARTNERS))
    expect(Math.max(...good.map((o) => o.until - o.iat))).toBe(TERM_MAX)
    expect(Object.keys(SCHEMAS.pattern).sort()).toEqual(
      ["exp", "home", "iat", "nonce", "partners", "pattern", "signer", "signer_key", "until"])
  })
  it("may designate reviewers, its one optional key (RT-6.70 step 8, #1643)", () => {
    expect([...REVIEWERS]).toEqual(["designated"])
    expect(Object.keys(OPTIONAL)).toEqual(["pattern"])
    expect(Object.keys(OPTIONAL.pattern ?? {})).toEqual(["reviewers"])
    const good = VECTORS.objects.filter((c) => c.kind === "pattern").map((c) => JSON.parse(String(c.bytes)))
    expect(new Set(good.map((o) => o.reviewers ?? ""))).toEqual(new Set(["", "designated"]))
  })
  for (const c of VECTORS.pattern_ties) {
    it(`takes both records of a same-second tie: ${c.why}`, () => {
      // The browser keeps no newest record; the host's order (pattern._newer) decides the tie.
      for (const raw of [c.first, c.second]) expect(parse(text(String(raw)))[0]).toBe("pattern")
    })
  }
})
