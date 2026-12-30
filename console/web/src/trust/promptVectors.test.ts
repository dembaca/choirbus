// The contract between the host, the bridge, the console and its page about one permission prompt (RT-6.13, RT-6.43
// step 15, ADR-022's amendment of 2026-12-23, #1380), as the shared vectors of tests/vectors/permission-prompt.json.
// Nothing in the console speaks it yet. The strict reader here is this test's own, the twin of the ones in
// mcp/tests/test_permission_prompt_vectors.py and services/bridge/internal/permission/contract_test.go. What the page
// has already is used and held to the file: the strict JSON reader, the digest, the verdict's object.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"

import { canonical, digest, fromHex, loads, SignedObjectError, unb64u, verifyAssertion, type Bytes, type Json } from "./signedobj"
import { PROMPT_MAX_BYTES, PROMPT_SALT_BYTES, promptDigest, splitPrompt, verdictObject } from "./verdict"

type Obj = Record<string, Json>
type Body = { why: string; rule: string; subject: string; body?: string; body_hex?: string; stored: number }
type Taken = { allow: string | null; tool: string | null; call: string | null; description: string | null }
type Joined = { state: string; signable: boolean; call: string | null; description: string | null; last: string | null; outcome: string | null }
type Row = Taken & { agent: string; home: string; id: string; state: string; salt: string; answerable: boolean }
type Pins = { anchor: string; rp_id: string; origin: string; keys: { cred: string; pub: string; alg: string }[] }
type Outcome = { when: string; answer: string | null; claude: string | null; post: [number, string] | null
  page: { state: string | null; last: string | null; outcome: string | null } }
type RouteRow = { why: string; agent: { reachable: boolean; release: string | null; mine: boolean }; messages: Body[]
  row: (Row & { last: string | null; outcome: string | null }) | null }
type Post = { why: string; given: { row?: string | null }; body: string; status: number; answer: Obj | null; publishes: string | null }
type Vectors = {
  requests: { prompts: (Body & { taken: Taken; dropped?: string; digest?: string })[]; notes: (Body & { close: boolean; outcome: string | null })[] }
  messages: { cases: Body[] }
  joined: { now: number; cases: (Joined & { why: string; messages: Body[]; digest?: string })[] }
  verdicts: { cases: Body[] }
  prompt_refs: { prefix: string; cases: { salt: string; ref: string }[]
    denies: { salt: string; agent: string; id: string; owner: string; cases: (Body & { effect: string; sender: string })[] } }
  outcomes: { cases: Outcome[] }
  route: { now: number; default: { row: string }; rows: RouteRow[]; posts: Post[] }
  chains: { now: number; owner: string; pins: Pins; cases: { why: string; digest: string; messages: Body[]; row: Row; signed: string; post: string
    verdict: { body: string } }[] }
}

const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-prompt.json", import.meta.url)), "utf8")) as Vectors
const utf8 = (s: string): Bytes => new TextEncoder().encode(s)
const rawOf = (c: Body): Bytes => (c.body === undefined ? fromHex(c.body_hex ?? "") : utf8(c.body))

// --- the reader -----------------------------------------------------------------------------

const need = (ok: boolean, rule: string): void => { if (!ok) throw new SignedObjectError(rule) }

function ruleOf(read: () => unknown): string {
  try {
    read()
  } catch (e) {
    if (e instanceof SignedObjectError) return e.rule
    throw e
  }
  return "ok"
}

function isUtf8(raw: Bytes): boolean {
  try {
    new TextDecoder("utf-8", { fatal: true }).decode(raw)
    return true
  } catch {
    return false
  }
}

function readObject(raw: Bytes, bound: number): Obj {
  need(raw.length <= bound, "body-size")
  need(isUtf8(raw), "utf8")
  const v = loads(raw, bound)
  need(typeof v === "object" && v !== null && !Array.isArray(v), "object")
  return v as Obj
}

const has = (o: Obj, k: string): boolean => Object.prototype.hasOwnProperty.call(o, k)

function keys(o: Obj, required: string, optional = ""): void {
  const must = required.split(" ")
  const may = optional.split(" ")
  need(must.every((k) => has(o, k)) && Object.keys(o).every((k) => must.includes(k) || may.includes(k)), "keys")
}

const ID = /^[a-km-z]{5}$/
const TOOL = /^[A-Za-z0-9_.:-]{1,128}$/
const AGENT = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/
const HOME = /^[a-z0-9][a-z0-9_-]{0,63}$/
const ANCHOR = /^[a-z0-9][a-z0-9._-]{0,63}$/
const ALLOW = ["plain", "signed", "terminal"]
const ENDS = ["allowed", "denied", "lapsed", "terminal"]

const matches = (v: unknown, re: RegExp): v is string => typeof v === "string" && re.test(v)
const oneOf = (v: unknown, words: string[], rule: string): void => need(typeof v === "string" && words.includes(v), rule)
const count = (v: unknown): number => {
  need(typeof v === "number" && v >= 0, "number")
  return v as number
}

function bytesOf(v: unknown, rule: string): Bytes {
  try {
    return unb64u(v)
  } catch {
    throw new SignedObjectError(rule)
  }
}

function saltOf(v: unknown): Bytes {
  const salt = bytesOf(v, "salt")
  need(salt.length === PROMPT_SALT_BYTES, "salt")
  return salt
}

/** Why the bridge takes a prompt with the new keys as `terminal` and drops its text, "" for no reason. */
function textFault(o: Obj): string {
  const given = ["call", "description"].filter((k) => has(o, k)).map((k) => o[k])
  if (given.length === 0) return o.allow === "signed" ? "offer" : ""
  if (given.length === 1) return "pair"
  const empty = o.allow === "signed" ? ["", "{}"] : [""]
  return sizeFault(given) || (empty.includes(String(given[0])) ? "empty-call" : "")
}

function sizeFault(given: Json[]): string {
  if (!given.every((t) => typeof t === "string")) return "type"
  if (given.some((t) => /\p{Cs}/u.test(t))) return "encoding"
  return utf8(given.join("")).length > PROMPT_MAX_BYTES ? "text-size" : ""
}

/** Checks what a prompt's request held before this design, and says whether it has the new keys. */
function readHead(o: Obj): boolean {
  oneOf(o.op, ["prompt"], "op")
  const isNew = ["tool", "salt", "allow", "call", "description"].some((k) => has(o, k))
  keys(o, `op channel id to name text${isNew ? " tool salt allow" : ""}`, isNew ? "call description" : "")
  need(matches(o.channel, HOME), "channel")
  need(matches(o.id, ID), "id")
  need(matches(o.to, ANCHOR), "to")
  need(typeof o.name === "string" && o.name !== "", "name")
  need(typeof o.text === "string" && o.text.trim() !== "", "text")
  return isNew
}

function readPrompt(raw: Bytes): { taken: Taken; dropped: string } {
  const o = readObject(raw, 65536)
  if (!readHead(o)) return { taken: { allow: null, tool: null, call: null, description: null }, dropped: "" }
  saltOf(o.salt)
  oneOf(o.allow, ALLOW, "allow")
  const fault = textFault(o)
  const tool = matches(o.tool, TOOL) ? o.tool : null
  const dropped = fault || (tool === null ? "tool" : "")
  const part = (k: string): string | null => (fault || !has(o, k) ? null : String(o[k]))
  return { taken: { allow: dropped ? "terminal" : String(o.allow), tool, call: part("call"), description: part("description") }, dropped }
}

function readNote(raw: Bytes): { close: boolean; outcome: string | null } {
  const o = readObject(raw, 65536)
  keys(o, "op channel id text", "close outcome")
  oneOf(o.op, ["note"], "op")
  need(matches(o.channel, HOME), "channel")
  need(matches(o.id, ID), "id")
  need(typeof o.text === "string" && o.text.trim() !== "", "text")
  const close = has(o, "close") ? o.close : false
  need(typeof close === "boolean", "close")
  if (!has(o, "outcome")) return { close: close === true, outcome: null }
  oneOf(o.outcome, [...ENDS, "refused"], "outcome")
  need(close === (o.outcome !== "refused"), "outcome-close")
  return { close: close === true, outcome: String(o.outcome) }
}

function partOf(subject: string): number {
  const m = /^prompt\.([^.]+)\.([^.~]+)~([a-km-z]{5})~([12])$/.exec(subject)
  need(m !== null && ANCHOR.test(m[1].replaceAll("~", ".")) && AGENT.test(m[2]), "subject")
  return Number(m?.[4])
}

function readTextMessage(o: Obj, part: number): void {
  keys(o, "v kind parts salt allow asked size call_size data iat exp", "tool last")
  saltOf(o.salt)
  need(!has(o, "tool") || matches(o.tool, TOOL), "tool")
  oneOf(o.allow, ALLOW, "allow")
  count(o.asked)
  const [parts, size, border] = [count(o.parts), count(o.size), count(o.call_size)]
  need(size <= PROMPT_MAX_BYTES, "text-size")
  need(border <= size, "call-size")
  need(border > 0 || size === 0, "empty-call")
  need(parts === (size <= 2048 ? 1 : 2), "parts")
  need(part <= parts, "part")
  need(bytesOf(o.data, "data").length === (part === 1 ? Math.min(size, 2048) : size - 2048), "data-size")
  need(o.allow === "terminal" || has(o, "tool"), "offer")
  need(o.allow !== "signed" || size > 0, "offer")
  need(!has(o, "last") || o.last === "refused", "last")
}

function readMessage(subject: string, raw: Bytes): { part: number; o: Obj; exp: number } {
  const part = partOf(subject)
  const o = readObject(raw, 4096)
  need(o.v === 1, "version")
  oneOf(o.kind, ["text", "closed"], "kind")
  if (o.kind === "text") readTextMessage(o, part)
  else {
    keys(o, "v kind closed iat exp", "outcome")
    count(o.closed)
    if (has(o, "outcome")) oneOf(o.outcome, ENDS, "outcome")
  }
  const [iat, exp] = [count(o.iat), count(o.exp)]
  need(iat < exp && exp <= iat + 1800, "times")
  return { part, o, exp }
}

const NOTHING: Joined = { state: "none", signable: false, call: null, description: null, last: null, outcome: null }
const SAME = ["parts", "salt", "tool", "allow", "asked", "size", "call_size"]

const agree = ([first, ...rest]: Obj[]): boolean =>
  first.parts === rest.length + 1 && rest.every((p) => SAME.every((k) => p[k] === first[k]))

function joinTexts(parts: Obj[]): Joined {
  const [first] = parts
  if (!agree(parts)) return { ...NOTHING, state: "cut" }
  if (first.size === 0) return { ...NOTHING, state: "withheld" }
  const data = Uint8Array.from(parts.flatMap((p) => Array.from(unb64u(p.data))))
  try {
    const [call, description] = splitPrompt(data, count(first.call_size))
    const last = parts.some((p) => has(p, "last")) ? "refused" : null
    return { ...NOTHING, state: "whole", signable: first.allow === "signed" && call !== "{}", call, description, last }
  } catch (e) {
    if (e instanceof SignedObjectError) return { ...NOTHING, state: "cut" }
    throw e
  }
}

/** What the messages of one prompt, in the stream's order, are together. */
function join(messages: Body[], now: number): Joined {
  const held = new Map<number, Obj>() // the newest of each part, in the stream's order
  for (const m of messages) {
    if (ruleOf(() => readMessage(m.subject, rawOf(m))) !== "ok") continue
    const { part, o, exp } = readMessage(m.subject, rawOf(m))
    if (exp <= now || now - m.stored > 1800) continue
    held.delete(part)
    held.set(part, o)
  }
  const end = [...held.values()].filter((o) => o.kind === "closed").pop()
  if (end) return { ...NOTHING, state: "closed", outcome: has(end, "outcome") ? String(end.outcome) : null }
  return held.size === 0 ? NOTHING : joinTexts([...held.entries()].sort(([a], [b]) => a - b).map(([, o]) => o))
}

function readVerdict(raw: Bytes): Obj {
  const o = readObject(raw, 8192)
  keys(o, "v kind agent request behavior", "proof prompt_ref")
  need(o.v === 1, "version")
  need(o.kind === "verdict", "kind")
  need(matches(o.agent, AGENT), "agent")
  need(matches(o.request, ID), "request")
  oneOf(o.behavior, ["allow", "deny"], "behavior")
  const allow = o.behavior === "allow"
  need(has(o, "proof") === allow, "proof")
  if (allow) need(bytesOf(o.proof, "proof").length > 0, "proof")
  need(!has(o, "prompt_ref") || (!allow && matches(o.prompt_ref, /^[0-9a-f]{64}$/)), "prompt-ref")
  return o
}

const refOf = (salt: string): Promise<string> => digest(new Uint8Array([...utf8(V.prompt_refs.prefix), ...saltOf(salt)]))

// --- the tests ------------------------------------------------------------------------------

const named = <T extends { why: string }>(cases: T[]) => cases.map((c) => [c.why, c] as const)

describe("RT-6.13 a permission prompt's contract, host to bridge (shared vectors)", () => {
  it.each(named(V.requests.prompts))("%s", async (_why, c) => {
    expect(ruleOf(() => readPrompt(rawOf(c)))).toBe(c.rule)
    if (c.rule !== "ok") return
    const { taken, dropped } = readPrompt(rawOf(c))
    expect(taken).toEqual(c.taken)
    expect(dropped).toBe(c.dropped ?? "")
    if (taken.call === null) return
    expect(await promptDigest(saltOf(readObject(rawOf(c), 65536).salt), taken.call, taken.description ?? "")).toBe(c.digest)
  })

  it.each(named(V.requests.notes))("note: %s", (_why, c) => {
    expect(ruleOf(() => readNote(rawOf(c)))).toBe(c.rule)
    if (c.rule === "ok") expect(readNote(rawOf(c))).toEqual({ close: c.close, outcome: c.outcome })
  })
})

describe("RT-6.43 a permission prompt's contract, bridge to console (shared vectors)", () => {
  it.each(named(V.messages.cases))("%s", (_why, c) => {
    expect(ruleOf(() => readMessage(c.subject, rawOf(c)))).toBe(c.rule)
  })

  it.each(named(V.joined.cases))("together: %s", async (_why, c) => {
    const got = join(c.messages, V.joined.now)
    expect(got).toEqual({ state: c.state, signable: c.signable, call: c.call, description: c.description, last: c.last, outcome: c.outcome })
    if (got.call === null) return
    const salt = saltOf(readObject(rawOf(c.messages[0]), 4096).salt)
    expect(await promptDigest(salt, got.call, got.description ?? "")).toBe(c.digest)
  })
})

describe("RT-6.43 a permission prompt's contract, console to host (shared vectors)", () => {
  it.each(named(V.verdicts.cases))("%s", (_why, c) => {
    expect(ruleOf(() => readVerdict(rawOf(c)))).toBe(c.rule)
  })

  it("a deny names its prompt by the hash of the salt", async () => {
    for (const c of V.prompt_refs.cases) expect(await refOf(c.salt)).toBe(c.ref)
  })

  it.each(named(V.prompt_refs.denies.cases))("a no: %s", async (_why, c) => {
    const open = V.prompt_refs.denies
    const ref = await refOf(open.salt)
    const effect = (): string => {
      if (ruleOf(() => readVerdict(rawOf(c))) !== "ok") return "dropped"
      const v = readVerdict(rawOf(c))
      const here = [c.sender, v.agent, v.request, has(v, "prompt_ref") ? v.prompt_ref : ref]
      return here.join() === [open.owner, open.agent, open.id, ref].join() ? "denied" : "ignored"
    }
    expect(effect()).toBe(c.effect)
  })

  it.each(named(V.chains.cases))("%s: what the page draws is what the passkey signed, and the verdict carries it", async (_why, c) => {
    const { row } = c
    expect(join(c.messages, V.chains.now)).toMatchObject({ state: "whole", signable: true, call: row.call, description: row.description })
    const signed = loads(utf8(c.signed)) as Obj
    const built = await verdictObject({ home: row.home, agent: row.agent, request: row.id, tool: row.tool ?? "", salt: saltOf(row.salt),
      call: row.call ?? "", description: row.description ?? "", anchor: V.chains.owner, key: String(signed.key), now: Number(signed.iat) })
    expect(built.digest).toBe(c.digest)
    expect(canonical({ ...built, nonce: signed.nonce })).toEqual(utf8(c.signed))

    const post = readObject(utf8(c.post), 8192)
    expect(readVerdict(utf8(c.verdict.body))).toEqual({ v: 1, kind: "verdict", ...post })
    const env = loads(unb64u(post.proof)) as { object: string; proofs: { assertion: Record<string, string> } }
    expect(unb64u(env.object)).toEqual(utf8(c.signed))
    const key = V.chains.pins.keys.find((k) => k.cred === signed.key)
    const a = env.proofs.assertion
    await verifyAssertion({ public: unb64u(key?.pub), alg: key?.alg ?? "", authenticatorData: unb64u(a.authenticator_data),
      clientDataJSON: unb64u(a.client_data_json), signature: unb64u(a.signature), challengeBytes: utf8(c.signed),
      rpId: V.chains.pins.rp_id, origin: V.chains.pins.origin })
  })
})

// --- the console's route and its page -----------------------------------------------------------

const ROW_KEYS = ["agent", "name", "home", "id", "text", "cut", "asked", "state", "closed", "where", "tool", "allow", "salt", "call",
  "description", "answerable", "doubt", "last", "outcome"]
/** Every answer the page can get to its POST: the state (null: none) and its status. */
const ANSWERS = ["401 null", "403 cross_site", "403 not_operator", "403 login_stale", "403 no_right", "404 unknown", "409 proof",
  "409 not_offered", "409 agent_gone", "409 agent_release", "413 body", "400 body", "415 media_type", "429 rate", "503 unavailable",
  "200 confirmed", "200 refused", "202 sent"]
const BESIDE: Record<string, string[]> = { login_stale: ["login"], no_right: ["login"], confirmed: ["outcome"] }
const said = (status: number, state: unknown): string => `${status} ${String(state)}`

const newEnough = (release: string | null): boolean => {
  const [major, minor] = (release ?? "0.0.0").split(".").map(Number)
  return major > 0 || minor >= 132
}

describe("RT-6.43 a permission prompt's row and the answer to it (shared vectors)", () => {
  it.each(named(V.route.rows))("row: %s", async (_why, c) => {
    const { row } = c
    if (row === null) return
    expect(Object.keys(row).sort()).toEqual([...ROW_KEYS].sort())
    const got = join(c.messages, V.route.now)
    expect([row.call, row.description, row.last, row.outcome]).toEqual([got.call, got.description, got.last, got.outcome])
    expect(row.salt).toBe(got.state === "whole" ? readObject(rawOf(c.messages[0]), 4096).salt : null)
    expect(row.answerable).toBe(got.signable && c.agent.reachable && newEnough(c.agent.release))
    if (!row.answerable) return
    const built = await verdictObject({ home: row.home, agent: row.agent, request: row.id, tool: row.tool ?? "", salt: saltOf(row.salt),
      call: row.call ?? "", description: row.description ?? "", anchor: V.chains.owner, key: V.chains.pins.keys[0].cred, now: V.route.now })
    expect(built.digest).toBe(await promptDigest(saltOf(row.salt), row.call ?? "", row.description ?? ""))
  })

  it.each(named(V.route.posts))("answer: %s", (_why, c) => {
    const { state = null, ...beside } = c.answer ?? {}
    expect(ANSWERS).toContain(said(c.status, state))
    // `login` beside `no_right` only where a new login may give the right
    const may = state === "no_right" && !has(beside, "login") ? [] : BESIDE[String(state)] ?? []
    expect(Object.keys(beside)).toEqual(may)
  })

  it.each(named(V.route.posts.filter((c) => c.publishes !== null)))("what goes to the host: %s", async (_why, c) => {
    const sent = readVerdict(utf8(c.publishes ?? ""))
    expect(sent).toEqual({ v: 1, kind: "verdict", ...readObject(utf8(c.body), 8192) })
    const row = V.route.rows.find((r) => r.why === (c.given.row ?? V.route.default.row))?.row
    expect([sent.agent, sent.request, row?.answerable]).toEqual([row?.agent, row?.id, true])
    if (sent.behavior === "deny") expect(sent.prompt_ref).toBe(await refOf(row?.salt ?? ""))
  })

  it("the answers are all in the vectors", () => {
    expect([...new Set(V.route.posts.map((c) => said(c.status, c.answer === null ? null : c.answer.state)))].sort()).toEqual([...ANSWERS].sort())
  })

  it.each(V.outcomes.cases.map((c) => [c.when, c] as const))("what the page hears and then shows: %s", (_when, c) => {
    if (c.post === null) return
    const [status, state] = c.post
    expect(ANSWERS).toContain(said(status, state))
    const { page } = c
    if (state === "confirmed" || state === "unknown") expect(page.state).toBe("closed")
    else expect([page.state, page.outcome, page.last]).toEqual(["open", null, state === "refused" ? "refused" : null])
    if (c.answer === "unsigned allow") expect([state, c.claude]).toEqual(["proof", null])
  })
})
