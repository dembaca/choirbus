// The signed objects of ADR-024 and ADR-022 in the browser: the canonical bytes, the strict
// reader and the checks of a signature (RT-6.52). The TypeScript twin of
// mcp/src/choirbus/signedobj.py: the same rules, run against the same vectors
// (tests/vectors/signed-approval.json, ADR-022 point 3), so that a page signs what a host
// reads. Nothing here holds a key or reads a clock: the caller passes in what it needs.
//
// What the console signs is the host's to judge; this module is for the console to build the
// bytes a person signs (`encode`), to refuse what it would never send (`parse`), and to check
// what it is shown (a MAC, an assertion) before it publishes anything. Three kinds for the
// person's own key, the follow record (ADR-030, RT-6.54) and `chat-approvals`, which approvals need a
// signature (ADR-025's amendment of 2026-12-23, #1379), `foreign-requests` (ADR-045, #1495) and
// `pattern`, a home owner's organisation pattern (ADR-026 point 3, #807): the kinds that invited other
// persons left with 0.123.0, and with them the code key and its WebAssembly module (Argon2id).

export const V = 1
export const INT_MAX = Number.MAX_SAFE_INTEGER // 2^53 - 1, as the Python reader's
export const SKEW_SEC = 60
export const MAX_OBJECT_BYTES = 8 * 1024

export const ALGS = ["ES256", "EdDSA", "RS256"] as const
export type Alg = (typeof ALGS)[number]
export const CLASSES = ["approach", "effect", "host"] as const
export const KINDS = ["owner-key", "key-added", "key-removed", "follow", "chat-approvals", "foreign-requests", "pattern", "mandate"] as const
export type Kind = (typeof KINDS)[number]

// Longest lives, in seconds (ADR-024 points 3, 5 and 6).
export const OWNER_KEY_LIFE = 10 * 60
export const KEY_ADDED_LIFE = 7 * 24 * 3600
export const TERM_MAX = 90 * 24 * 3600
// A mandate's longest term (ADR-025's amendment of 2026-12-30, #1383): 30 days, as the console's
// date field allows today; a note at most as the bridge's record takes one.
export const MANDATE_TERM = 30 * 24 * 3600
export const MANDATE_NOTE_MAX = 200

export const OWNER_CODE_LEN = 16 // characters of base32: 80 bits (ADR-024 point 3)

/** An object or a signature that is refused. `rule` is the short word of the vectors. */
export class SignedObjectError extends Error {
  readonly rule: string
  constructor(rule: string, text = "") {
    super(text ? `${rule}: ${text}` : rule)
    this.name = "SignedObjectError"
    this.rule = rule
  }
}

/** Bytes WebCrypto accepts: an ArrayBuffer-backed array, not a shared one. */
export type Bytes = Uint8Array<ArrayBuffer>

export type Json = null | boolean | number | string | Json[] | { [k: string]: Json }

// --- base64url and canonical bytes ---------------------------------------------------------

const B64U = /^[A-Za-z0-9_-]*$/

export function b64u(data: Bytes): string {
  let bin = ""
  for (const b of data) bin += String.fromCharCode(b)
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")
}

/** The bytes of a base64url text without padding. Strict, as the Python reader: no padding,
 * no other character, no length a whole number of bytes cannot have, no trailing bits that
 * are not zero (one text per byte string, as a signature's challenge needs). */
export function unb64u(text: unknown): Bytes {
  if (typeof text !== "string" || !B64U.test(text) || text.length % 4 === 1) {
    throw new SignedObjectError("base64url", "not base64url without padding")
  }
  let bin: string
  try {
    bin = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4))
  } catch {
    throw new SignedObjectError("base64url", "does not decode")
  }
  const data = Uint8Array.from(bin, (c) => c.charCodeAt(0))
  if (b64u(data) !== text) throw new SignedObjectError("base64url", "trailing bits are not zero")
  return data
}

export function hex(data: Bytes): string {
  return Array.from(data, (b) => b.toString(16).padStart(2, "0")).join("")
}

export function fromHex(text: string): Bytes {
  if (text.length % 2 !== 0 || !/^[0-9a-f]*$/i.test(text)) throw new SignedObjectError("hex", "not hex")
  return Uint8Array.from(text.match(/../g) ?? [], (h) => parseInt(h, 16))
}

const enc = new TextEncoder()
const bytesOf = (text: string): Bytes => enc.encode(text)

/** A text with an unpaired surrogate has no UTF-8 form. */
function hasLoneSurrogate(text: string): boolean {
  return /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(text)
}

function comparePoints(a: string, b: string): number {
  // Python sorts keys by code point; JavaScript's default is by UTF-16 unit, which differs
  // for a character above U+FFFF against one from U+E000 to U+FFFF.
  const x = Array.from(a, (c) => c.codePointAt(0) as number)
  const y = Array.from(b, (c) => c.codePointAt(0) as number)
  for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i] - y[i]
  return x.length - y.length
}

/** Only a literal's own kind of object: not a Date, a Uint8Array, a Map or a class instance. */
function isPlainObject(v: unknown): v is object {
  if (typeof v !== "object" || v === null) return false
  const proto = Object.getPrototypeOf(v)
  return proto === Object.prototype || proto === null
}

/** A list without holes: `[, "a"]` has no JSON form. */
function plainList(v: unknown[], strict: boolean): Json[] {
  for (let i = 0; i < v.length; i++) {
    if (!(i in v)) throw new SignedObjectError("encoding", "a hole in a list")
  }
  return v.map((x) => plain(x, strict))
}

/** `strict` also refuses an unpaired surrogate; `loads` leaves that to the kind's text check, which
 * names it `schema` as the Python twin does. */
function plain(v: unknown, strict = true): Json {
  if (v === null || typeof v === "boolean") return v
  if (typeof v === "string") {
    if (strict && hasLoneSurrogate(v)) throw new SignedObjectError("encoding", "an unpaired surrogate")
    return v
  }
  if (typeof v === "number") {
    if (!Number.isInteger(v)) throw new SignedObjectError("number", "a float: integers only")
    if (Math.abs(v) > INT_MAX) throw new SignedObjectError("number", "an integer above 2^53 - 1")
    return v
  }
  if (Array.isArray(v)) return plainList(v, strict)
  if (isPlainObject(v)) {
    // a null-prototype object and defineProperty: a key "__proto__" is data, never the prototype
    const out: { [k: string]: Json } = Object.create(null)
    for (const [k, x] of Object.entries(v)) {
      Object.defineProperty(out, k, { value: plain(x, strict), enumerable: true, writable: true, configurable: true })
    }
    return out
  }
  throw new SignedObjectError("encoding", `a ${typeof v} has no JSON form`)
}

function write(v: Json): string {
  if (v === null || typeof v === "boolean" || typeof v === "number") return JSON.stringify(v)
  if (typeof v === "string") return JSON.stringify(v)
  if (Array.isArray(v)) return `[${v.map(write).join(",")}]`
  const keys = Object.keys(v).sort(comparePoints)
  return `{${keys.map((k) => `${JSON.stringify(k)}:${write(v[k])}`).join(",")}}`
}

/** The canonical bytes of a JSON value: sorted keys, no spaces, UTF-8 not escaped, and only
 * what a signed object may hold (integers up to 2^53 - 1, no float). */
export function canonical(obj: unknown): Bytes {
  return bytesOf(write(plain(obj)))
}

/** The digest of an object's canonical bytes (the vectors name it): SHA-256, 64 lower-case
 * hex characters. */
export async function digest(raw: Bytes): Promise<string> {
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", raw)))
}

// --- the strict reader ---------------------------------------------------------------------

// JSON.parse cannot tell a duplicate key, 1.0 from 1 or a lone surrogate escape from a
// character, so the reader is its own: integers only, no duplicate key, nothing after the value.
class Reader {
  private i = 0
  constructor(private readonly s: string) {}

  value(): Json {
    const v = this.any(0)
    this.ws()
    if (this.i !== this.s.length) throw new SignedObjectError("json", "text after the value")
    return v
  }

  private ws(): void {
    while (this.i < this.s.length && " \t\n\r".includes(this.s[this.i])) this.i++
  }

  private any(depth: number): Json {
    if (depth > 64) throw new SignedObjectError("json", "nested too deep")
    this.ws()
    const c = this.s[this.i]
    if (c === "{") return this.object(depth)
    if (c === "[") return this.array(depth)
    if (c === '"') return this.string()
    if (c === "-" || (c >= "0" && c <= "9")) return this.number()
    for (const [word, val] of [["true", true], ["false", false], ["null", null]] as const) {
      if (this.s.startsWith(word, this.i)) { this.i += word.length; return val }
    }
    // Python's reader names these "number": NaN, Infinity and -Infinity are no JSON.
    if (/^(NaN|-?Infinity)/.test(this.s.slice(this.i, this.i + 9))) {
      throw new SignedObjectError("number", "NaN and Infinity are no JSON")
    }
    throw new SignedObjectError("json", "not JSON")
  }

  private object(depth: number): Json {
    const out: { [k: string]: Json } = {}
    this.i++
    this.ws()
    if (this.s[this.i] === "}") { this.i++; return out }
    for (;;) {
      this.ws()
      if (this.s[this.i] !== '"') throw new SignedObjectError("json", "a key is needed")
      const k = this.string()
      if (Object.prototype.hasOwnProperty.call(out, k)) throw new SignedObjectError("duplicate-key", k)
      this.ws()
      if (this.s[this.i++] !== ":") throw new SignedObjectError("json", "a colon is needed")
      Object.defineProperty(out, k, { value: this.any(depth + 1), enumerable: true, writable: true,
        configurable: true })
      this.ws()
      const c = this.s[this.i++]
      if (c === "}") return out
      if (c !== ",") throw new SignedObjectError("json", "a comma or } is needed")
    }
  }

  private array(depth: number): Json {
    const out: Json[] = []
    this.i++
    this.ws()
    if (this.s[this.i] === "]") { this.i++; return out }
    for (;;) {
      out.push(this.any(depth + 1))
      this.ws()
      const c = this.s[this.i++]
      if (c === "]") return out
      if (c !== ",") throw new SignedObjectError("json", "a comma or ] is needed")
    }
  }

  private string(): string {
    const start = this.i++
    for (;;) {
      if (this.i >= this.s.length) throw new SignedObjectError("json", "a string is not closed")
      const c = this.s[this.i]
      if (c === '"') { this.i++; break }
      if (c < " ") throw new SignedObjectError("json", "a control character in a string")
      this.i += c === "\\" ? 2 : 1
    }
    try {
      return JSON.parse(this.s.slice(start, this.i)) as string
    } catch {
      throw new SignedObjectError("json", "a bad escape")
    }
  }

  private number(): Json {
    if (this.s.startsWith("-Infinity", this.i)) throw new SignedObjectError("number", "-Infinity is no JSON")
    const m = /^-?(0|[1-9][0-9]*)([.eE][-+0-9eE.]*)?/.exec(this.s.slice(this.i))
    if (m === null) throw new SignedObjectError("json", "not a number")
    this.i += m[0].length
    if (m[2] !== undefined) throw new SignedObjectError("number", `${m[0]}: integers only`)
    const n = Number(m[0])
    if (!Number.isSafeInteger(n)) throw new SignedObjectError("number", "an integer above 2^53 - 1")
    return n
  }
}

/** The JSON value of bytes, strictly: UTF-8 without a BOM, no duplicate key, no float, no NaN,
 * no integer above 2^53 - 1. It does not check the bytes are canonical: `parse` does. */
export function loads(raw: Bytes, limit = MAX_OBJECT_BYTES): Json {
  if (!(raw instanceof Uint8Array) || raw.length > limit) {
    throw new SignedObjectError("size", `more than ${limit} bytes`)
  }
  let text: string
  try {
    text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(raw)
  } catch {
    throw new SignedObjectError("json", "not UTF-8")
  }
  const value = new Reader(text).value()
  if (text.startsWith("﻿")) throw new SignedObjectError("json", "a byte order mark")
  plain(value, false)
  return value
}

// --- the kinds -----------------------------------------------------------------------------

type Check = (v: unknown) => void
const bad = (text: string): SignedObjectError => new SignedObjectError("schema", text)

// What no text of an object may hold: controls (C0, DEL, C1), format characters (the bidi
// controls, zero-width ones), the line and paragraph separators and unpaired surrogates.
const REFUSED = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}]/u
const points = (s: string): number => Array.from(s).length

const isInt = (lo = 0, hi = INT_MAX): Check => (v) => {
  if (typeof v !== "number" || !Number.isInteger(v) || v < lo || v > hi) {
    throw bad(`an integer from ${lo} to ${hi} is needed`)
  }
}

const isStr = (maxlen: number, minlen = 1): Check => (v) => {
  if (typeof v !== "string" || points(v) < minlen || points(v) > maxlen) {
    throw bad(`a text of ${minlen} to ${maxlen} characters is needed`)
  }
  if (REFUSED.test(v)) throw bad("a control, format, line-separator or unpaired surrogate character")
}

const isBytes = (n?: number, maxlen = 1024, minlen = 1): Check => (v) => {
  const data = unb64u(v)
  if ((n !== undefined && data.length !== n) || data.length < minlen || data.length > maxlen) {
    throw bad("a byte string of the wrong length")
  }
}

const isEnum = (...values: string[]): Check => (v) => {
  if (typeof v !== "string" || !values.includes(v)) throw bad(`one of ${values.join(", ")} is needed`)
}

type Schema = Record<string, Check>

/** `v` holds exactly the keys of `schema`, and of `optional` those it has, each passing its check. */
function fit(v: unknown, schema: Schema, optional: Schema = {}): void {
  if (typeof v !== "object" || v === null || Array.isArray(v)) throw bad("an object is needed")
  const have = Object.keys(v)
  const extra = have.filter((k) => !Object.hasOwn(schema, k) && !Object.hasOwn(optional, k)).sort()
  if (extra.length > 0) throw bad(`a key the kind does not have: ${extra[0]}`)
  const missing = Object.keys(schema).filter((k) => !have.includes(k)).sort()
  if (missing.length > 0) throw bad(`a key is missing: ${missing[0]}`)
  for (const [k, check] of Object.entries(schema)) check((v as Record<string, unknown>)[k])
  for (const [k, check] of Object.entries(optional)) if (have.includes(k)) check((v as Record<string, unknown>)[k])
}

const isObj = (schema: Schema): Check => (v) => fit(v, schema)

const isList = (item: Check, lo: number, hi: number): Check => (v) => {
  if (!Array.isArray(v) || v.length < lo || v.length > hi) throw bad(`a list of ${lo} to ${hi} entries is needed`)
  v.forEach(item)
  if (new Set(v.map((x) => write(plain(x)))).size !== v.length) throw bad("an entry twice")
}

const ANCHOR = isStr(128)
const NAME = isStr(128)
export const FOLLOW_MAX = 16 // persons and hosts a follow record names at most
export const FOLLOW_REPO_MAX = 256
// A follow record's repo pattern: a git remote as `host/path` in lower case, `*` for any run of signs,
// "" for none. No regular expression: one from a record could keep a host's server busy.
const REPO: Check = (v) => {
  if (typeof v !== "string" || v.length > FOLLOW_REPO_MAX || !/^[a-z0-9._~/*-]*$/.test(v)) {
    throw bad("a repo pattern is needed: lower case letters, digits and ._~/-, with * for any run")
  }
}
// A home's name by the directory's channel rule (RT-6.39 step 1).
const HOME: Check = (v) => {
  if (typeof v !== "string" || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(v)) throw bad("a home's name is needed")
}
// Which approvals need a signature (ADR-025's amendment of 2026-12-23, points 1 and 2; #1379): all, all but
// routine, those for the host only, none. The strictest comes first and is the default.
export const APPROVAL_LEVELS = ["all", "most", "host", "none"] as const
export type ApprovalLevel = (typeof APPROVAL_LEVELS)[number]
export const APPROVAL_HOMES_MAX = 16 // homes with a level of their own in one record
// A level by its shape only: a later release may add one, and a reader that does not know it reads `all`
// (`chatApprovalLevel`) instead of refusing the whole record.
const LEVEL: Check = (v) => {
  if (typeof v !== "string" || !/^[a-z]{1,16}$/.test(v)) throw bad("a level is needed: one word of 1 to 16 lower case letters")
}
// Whose requests a person's agents answer without an ask (ADR-045 points 1 and 2; #1495): nobody's, the persons
// the person approved, the home's members. Without a record the host keeps today's rule. Read by shape (LEVEL).
export const FOREIGN_LEVELS = ["nobody", "approved", "members"] as const
export type ForeignLevel = (typeof FOREIGN_LEVELS)[number]
export const FOREIGN_HOMES_MAX = APPROVAL_HOMES_MAX
export const FOREIGN_PEOPLE_MAX = 32 // approved persons in all homes of one record together
export const FOREIGN_OBJECT_MAX = 5 * 1024 // its canonical bytes: with base64url and a passkey's proof under 8 KiB
// An approved person's anchor as the bus names it (natsbus.OWNER_RE).
const PERSON: Check = (v) => {
  if (typeof v !== "string" || !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(v)) {
    throw bad("an anchor is needed: lower case letters, digits and ._-, at most 64")
  }
}
// A mandate record's `coordinator` (#1383): the name of the home whose crown gives the tasks, or ''
// to end the mandate — "this home's coordinator" — as a follow that names nobody ends the follow.
// Never a person: the crown resolves whoever holds it then.
const COORDINATOR: Check = (v) => {
  if (v === "") return
  HOME(v)
}
// A home's organisation pattern (ADR-026 points 1 and 3; #807): today's crown, or none. Read by value, not by
// shape: a record with a pattern this release does not know is refused whole.
export const PATTERNS = ["coordinator", "ad-hoc"] as const
export type Pattern = (typeof PATTERNS)[number]
export const PARTNERS = ["allowed", "none"] as const // whether the home allows the owner's conversation partner
// Whether the home has designated reviewers (ADR-026's amendment of 2026-12-30, point 3; RT-6.70, #1643): an
// optional key with this one value; absent means none. Any other value, "none" included, refuses the record whole.
export const REVIEWERS = ["designated"] as const
// A key as a pin holds it (ADR-024 point 1): the credential's id, its public key as SPKI, the
// algorithm and the device label.
const KEY = isObj({ cred: isBytes(undefined, 1024), pub: isBytes(undefined, 1024),
  alg: isEnum(...ALGS), label: isStr(64) })
const TIMES: Schema = { iat: isInt(), exp: isInt(), nonce: isBytes(16) }
const SIGNER_KEY = isBytes(undefined, 1024)

export const SCHEMAS: Record<Kind, Schema> = {
  "owner-key": { anchor: ANCHOR, host: NAME, key: KEY, rp: isStr(253), origin: isStr(256), ...TIMES },
  "key-added": { signer: ANCHOR, signer_key: SIGNER_KEY, key: KEY, ...TIMES },
  "key-removed": { signer: ANCHOR, signer_key: SIGNER_KEY, target: isBytes(undefined, 1024), ...TIMES },
  // ADR-030 point 3 (RT-6.54): the person's agents in `home`, a home of another person, follow its
  // crown. `persons`: whose crown; `owner` "any": the home's owner, whoever it is, only with
  // `sandboxed` "yes"; `repo`: a pattern the agent's git remote must match as a whole (`host/path`, `*` for any run of signs), "" none; `hosts`:
  // the host names it counts on, none: all. One that names nobody ends the follow.
  follow: { signer: ANCHOR, signer_key: SIGNER_KEY, home: HOME, persons: isList(ANCHOR, 0, FOLLOW_MAX),
    owner: isEnum("named", "any"), sandboxed: isEnum("yes", "no"), repo: REPO,
    hosts: isList(NAME, 0, FOLLOW_MAX), until: isInt(), ...TIMES },
  // ADR-025's amendment of 2026-12-23, point 2 (#1379): which approvals of the person's agents need a signature.
  // `default`: the level of every home `homes` does not name. A newer record replaces the whole one before.
  "chat-approvals": { signer: ANCHOR, signer_key: SIGNER_KEY, default: LEVEL,
    homes: isList(isObj({ home: HOME, level: LEVEL }), 0, APPROVAL_HOMES_MAX), until: isInt(), ...TIMES },
  // ADR-045 point 2 (#1495): whose foreign requests the person's agents answer without an ask. `default`: the
  // level of every home `homes` does not name; each home's `people`: the anchors approved there. A newer record
  // replaces the whole one before.
  "foreign-requests": { signer: ANCHOR, signer_key: SIGNER_KEY, default: LEVEL,
    homes: isList(isObj({ home: HOME, level: LEVEL, people: isList(PERSON, 0, FOREIGN_PEOPLE_MAX) }), 0,
      FOREIGN_HOMES_MAX), until: isInt(), ...TIMES },
  // ADR-026 point 3 (#807): the organisation pattern the home's owner sets for `home`, and whether it allows the
  // owner's conversation partner; `until` at most 90 days after `iat`. Any other key refuses it whole.
  pattern: { signer: ANCHOR, signer_key: SIGNER_KEY, home: HOME, pattern: isEnum(...PATTERNS),
    partners: isEnum(...PARTNERS), until: isInt(), ...TIMES },
  // ADR-025's amendment of 2026-12-30 (#1383): whose crown's tasks the home's agents accept. `home`:
  // the home itself, as the carrier's subject names it (follow._suspend's rule); `coordinator`:
  // the name of the home whose crown gives the tasks, '' ending the mandate ("this home's
  // coordinator"); `until` at most 30 days after `iat`; `note` at most 200 characters, '' at the end.
  mandate: { signer: ANCHOR, signer_key: SIGNER_KEY, home: HOME, coordinator: COORDINATOR,
    until: isInt(), note: isStr(MANDATE_NOTE_MAX, 0), ...TIMES },
}

/** The keys a kind may leave out, beside SCHEMAS' (which it must hold); any key in neither refuses the object.
 * `pattern`'s `reviewers` (ADR-026's amendment of 2026-12-30, point 3): absent, the home has none. */
export const OPTIONAL: Partial<Record<Kind, Schema>> = { pattern: { reviewers: isEnum(...REVIEWERS) } }

/** The longest life of each kind's `exp` after its `iat` (points 3 and 5). */
export const LIFE: Record<Kind, number> = {
  "owner-key": OWNER_KEY_LIFE, "key-added": KEY_ADDED_LIFE, "key-removed": KEY_ADDED_LIFE,
  follow: KEY_ADDED_LIFE, "chat-approvals": KEY_ADDED_LIFE, "foreign-requests": KEY_ADDED_LIFE,
  pattern: KEY_ADDED_LIFE, mandate: KEY_ADDED_LIFE,
}

export type SignedObject = { v: 1; kind: Kind; iat: number; exp: number; nonce: string } & Record<string, Json>

function checkTerm(o: Record<string, unknown>): void {
  const iat = o.iat as number
  const until = o.until as number
  if (!(iat < until && until <= iat + TERM_MAX)) {
    throw new SignedObjectError("term", "until must be after iat and at most 90 days after it")
  }
}

// What a kind holds beyond its keys, their types and its life, whatever the clock says. The rules are the
// host's (signedobj.py).
const KIND_RULES: Partial<Record<Kind, (o: Record<string, unknown>) => void>> = {
  follow: (o) => {
    checkTerm(o)
    if (o.owner === "any" && (o.sandboxed !== "yes" || (o.persons as unknown[]).length > 0)) {
      throw bad("the home's owner, whoever it is, is followed by sandboxed agents only, and names no person")
    }
  },
  "chat-approvals": (o) => checkHomes(o),
  "foreign-requests": (o) => {
    checkHomes(o)
    const people = (o.homes as { people: unknown[] }[]).reduce((n, e) => n + e.people.length, 0)
    if (people > FOREIGN_PEOPLE_MAX) throw bad(`more than ${FOREIGN_PEOPLE_MAX} approved persons`)
    if (bytesOf(write(o as Json)).length > FOREIGN_OBJECT_MAX) throw bad(`a record over ${FOREIGN_OBJECT_MAX} bytes`)
  },
  pattern: (o) => checkTerm(o),
  mandate: (o) => {
    const iat = o.iat as number
    const until = o.until as number
    if (!(iat < until && until <= iat + MANDATE_TERM)) {
      throw new SignedObjectError("term", "until must be after iat and at most 30 days after it")
    }
    if (o.coordinator === o.home) {
      throw bad("a mandate of the home's own coordinator is the end: leave coordinator empty")
    }
    if (o.coordinator === "" && o.note !== "") throw bad("an end carries no note")
  },
}

function checkHomes(o: Record<string, unknown>): void {
  checkTerm(o)
  const homes = (o.homes as { home: string }[]).map((e) => e.home)
  if (new Set(homes).size !== homes.length) throw bad("a home twice")
}

/** The kind of an object that has the shape of one of `KINDS`: `v` 1, a known `kind` and
 * exactly its keys with their types. Fails closed on anything else. */
export function checkObject(obj: unknown): Kind {
  if (typeof obj !== "object" || obj === null || Array.isArray(obj)) throw bad("an object is needed")
  const o = obj as Record<string, unknown>
  if (o.v !== V) throw new SignedObjectError("version", "an unknown v")
  const kind = o.kind
  if (typeof kind !== "string" || !Object.hasOwn(SCHEMAS, kind)) throw new SignedObjectError("kind", "an unknown kind")
  const body = Object.fromEntries(Object.entries(o).filter(([k]) => k !== "v" && k !== "kind"))
  fit(body, SCHEMAS[kind as Kind], OPTIONAL[kind as Kind])
  const iat = o.iat as number
  const exp = o.exp as number
  if (exp <= iat || exp - iat > LIFE[kind as Kind]) {
    throw new SignedObjectError("life", "exp must be after iat and within the kind's longest life")
  }
  KIND_RULES[kind as Kind]?.(o)
  return kind as Kind
}

/** What `chatApprovalLevel` reads of a parsed `chat-approvals` record. */
export type ChatApprovals = { default: string; homes: { home: string; level: string }[] }

/** The level a parsed `chat-approvals` record gives `home`: the home's own entry, else `default`; `all`, the
 * strictest, for a value that is none of APPROVAL_LEVELS (never the default instead). It judges neither the
 * time, nor who signed, nor whether a newer record exists. */
export function chatApprovalLevel(record: ChatApprovals, home: string): ApprovalLevel {
  const level = record.homes.find((e) => e.home === home)?.level ?? record.default
  return APPROVAL_LEVELS.find((known) => known === level) ?? "all"
}

/** A person's anchor in the one spelling a `foreign-requests` record stores and every comparison uses: dots, as an
 * agent's attestation (`owner_anchor`) and the login service's `member_anchors` give it. A NATS subject's token
 * writes `~` for each `.`; this turns it back, wherever an anchor comes from. "" for anything that is no anchor then. The host's twin is
 * `foreignrequests.anchor`. */
export function normalAnchor(given: unknown): string {
  if (typeof given !== "string") return ""
  const got = given.replaceAll("~", ".")
  return /^[a-z0-9][a-z0-9._-]{0,63}$/.test(got) ? got : ""
}

/** What `foreignRequestLevel` reads of a parsed `foreign-requests` record. */
export type ForeignRequests = { default: string; homes: { home: string; level: string; people: string[] }[] }

/** [level, people] a parsed `foreign-requests` record gives `home`: the home's own entry, else `default` with
 * nobody approved. The level as written; one that is none of FOREIGN_LEVELS the host reads as today's rule.
 * It judges neither the time, nor who signed, nor whether a newer record exists. */
export function foreignRequestLevel(record: ForeignRequests, home: string): [string, string[]] {
  const entry = record.homes.find((e) => e.home === home)
  return entry === undefined ? [record.default, []] : [entry.level, [...entry.people]]
}

/** The canonical bytes of an object of a known kind, checked as `parse` checks. */
export function encode(obj: Record<string, unknown>): Bytes {
  // Read the object once (`plain` takes each own value a single time, a getter included), then
  // check and write that snapshot: what is checked is what is encoded.
  const snapshot = plain(obj)
  checkObject(snapshot)
  return bytesOf(write(snapshot))
}

/** [kind, object] of the bytes a signature covers, or a SignedObjectError. The bytes must be the
 * object's canonical bytes: a reader that accepted another spelling would let a signature cover
 * bytes it did not check. */
export function parse(raw: Bytes): [Kind, SignedObject] {
  const obj = loads(raw)
  const kind = checkObject(obj)
  const again = canonical(obj)
  if (again.length !== raw.length || again.some((b, i) => b !== raw[i])) {
    throw new SignedObjectError("not-canonical", "the bytes are not the canonical ones")
  }
  return [kind, obj as SignedObject]
}

/** The times of an object that may reach a host late: `iat` no later than now plus the skew. */
export function checkSignedTimes(obj: { iat: number }, now: number, skew = SKEW_SEC): void {
  if (obj.iat > now + skew) throw new SignedObjectError("iat-future", "signed in the future")
}

/** The live window of an object a host takes only while it is fresh (an `owner-key`). */
export function checkWindow(obj: { kind: Kind; iat: number; exp: number }, now: number, skew = SKEW_SEC): void {
  checkSignedTimes(obj, now, skew)
  if (obj.exp <= now) throw new SignedObjectError("expired", "expired")
  if (obj.exp > now + LIFE[obj.kind] + skew) throw new SignedObjectError("life", "valid longer than this kind may be")
}

// --- the code and the owner-key's MAC ----------------------------------------------------

/** A code as the person typed it: spaces and hyphens dropped, upper case. */
export function normaliseCode(code: string, length: number): string {
  const text = code.replace(/[\s-]/g, "").toUpperCase()
  if (text.length !== length || !/^[A-Z2-7]+$/.test(text)) {
    throw new SignedObjectError("code", `${length} characters of A-Z and 2-7 are needed`)
  }
  return text
}

/** HMAC-SHA-256 over the canonical bytes of an `owner-key`, keyed by the one-time code. */
export async function ownerKeyMac(code: string, message: Bytes): Promise<Bytes> {
  const key = await crypto.subtle.importKey("raw", bytesOf(normaliseCode(code, OWNER_CODE_LEN)),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"])
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, message))
}

export async function verifyOwnerKeyMac(code: string, message: Bytes, mac: Bytes): Promise<void> {
  const want = await ownerKeyMac(code, message)
  let diff = want.length ^ mac.length
  for (let i = 0; i < want.length; i++) diff |= want[i] ^ (mac[i] ?? 0)
  if (diff !== 0) throw new SignedObjectError("mac", "the MAC does not match the code")
}

// --- a passkey's assertion -----------------------------------------------------------------

const FLAG_UP = 0x01
const FLAG_UV = 0x04

const derBad = (): never => { throw new SignedObjectError("signature", "not a DER ECDSA signature") }

/** One DER INTEGER at `at` (short-form length, not negative) as at most 32 bytes without its
 * leading zeros, and where the next item starts. */
function derInt(der: Bytes, at: number): [Bytes, number] {
  const len = der[at + 1]
  const ok = der[at] === 0x02 && len !== undefined && len > 0 && len <= 0x7f && at + 2 + len <= der.length
  if (!ok) return derBad()
  let v = der.slice(at + 2, at + 2 + len)
  if (v[0] & 0x80) derBad()
  // a leading zero byte only where the next byte would make the number negative (DER minimal form)
  if (v.length > 1 && v[0] === 0) {
    if (!(v[1] & 0x80)) derBad()
    v = v.slice(1)
  }
  if (v.length > 32) derBad()
  return [v, at + 2 + len]
}

/** A DER ECDSA signature (SEQUENCE of two INTEGERs) as the raw r||s WebCrypto verifies. A raw
 * r||s of the same length is no DER and fails here, as WebAuthn's form is DER only. */
function derToRaw(der: Bytes): Bytes {
  if (der[0] !== 0x30 || der[1] === undefined || der[1] > 0x7f || der[1] !== der.length - 2) derBad()
  const [r, next] = derInt(der, 2)
  const [s, end] = derInt(der, next)
  if (end !== der.length) derBad()
  const raw = new Uint8Array(64)
  raw.set(r, 32 - r.length)
  raw.set(s, 64 - s.length)
  return raw
}

async function importPublic(spki: Bytes, alg: string): Promise<CryptoKey> {
  const algo = alg === "ES256" ? { name: "ECDSA", namedCurve: "P-256" }
    : alg === "EdDSA" ? { name: "Ed25519" }
    : alg === "RS256" ? { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" } : null
  if (algo === null) throw new SignedObjectError("key", `the key is not one for ${alg}`)
  let key: CryptoKey
  try {
    key = await crypto.subtle.importKey("spki", spki, algo, false, ["verify"])
  } catch {
    throw new SignedObjectError("key", `the key is not an SPKI key for ${alg}`)
  }
  const bits = (key.algorithm as { modulusLength?: number }).modulusLength
  if (alg === "RS256" && (bits ?? 0) < 2048) throw new SignedObjectError("key", "an RSA key under 2048 bits")
  return key
}

export type Assertion = {
  public: Bytes
  alg: string
  authenticatorData: Bytes
  clientDataJSON: Bytes
  signature: Bytes
  challengeBytes: Bytes
  rpId: string
  origin: string
}

function clientDataOf(json: Bytes): Record<string, unknown> {
  let client: unknown
  try {
    client = new Reader(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(json)).value()
  } catch {
    throw new SignedObjectError("client-data", "clientDataJSON does not decode")
  }
  if (typeof client !== "object" || client === null || Array.isArray(client)) {
    throw new SignedObjectError("client-data", "clientDataJSON is no object")
  }
  return client as Record<string, unknown>
}

async function sha256(data: Bytes): Promise<Bytes> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", data))
}

/** What clientDataJSON must say: the type, no cross-origin, the pinned origin and the challenge
 * of SHA-256 of the bytes that were to be signed. */
async function checkClientData(a: Assertion): Promise<void> {
  const c = clientDataOf(a.clientDataJSON)
  if (c.type !== "webauthn.get") throw new SignedObjectError("client-type", "the type is not webauthn.get")
  if (c.crossOrigin !== undefined && c.crossOrigin !== null && c.crossOrigin !== false) {
    throw new SignedObjectError("cross-origin", "signed in a cross-origin frame")
  }
  if (c.origin !== a.origin) throw new SignedObjectError("origin", "not the pinned origin")
  if (c.challenge !== b64u(await sha256(a.challengeBytes))) {
    throw new SignedObjectError("challenge", "another wording was signed")
  }
}

/** What the authenticator data must say: the pinned relying party's hash, presence and user
 * verification (always). */
async function checkAuthData(ad: Bytes, rpId: string): Promise<void> {
  if (ad.length < 37) throw new SignedObjectError("auth-data", "the authenticator data is too short")
  const rp = await sha256(bytesOf(rpId))
  if (rp.some((b, i) => b !== ad[i])) throw new SignedObjectError("rp-id", "signed for another relying party")
  if (!(ad[32] & FLAG_UP)) throw new SignedObjectError("presence", "no presence of the person")
  if (!(ad[32] & FLAG_UV)) throw new SignedObjectError("user-verification", "no user verification")
}

async function signatureHolds(a: Assertion, key: CryptoKey, signed: Bytes): Promise<boolean> {
  try {
    if (a.alg === "ES256") {
      return await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, derToRaw(a.signature), signed)
    }
    const algo = a.alg === "EdDSA" ? { name: "Ed25519" } : { name: "RSASSA-PKCS1-v1_5" }
    return await crypto.subtle.verify(algo, key, a.signature, signed)
  } catch (e) {
    if (e instanceof SignedObjectError) throw e
    return false
  }
}

/** A WebAuthn assertion over `challengeBytes` (the canonical bytes of an object), against the key
 * a host pinned (ADR-022 point 5, step 5). `alg` is the pin's, never the assertion's. */
export async function verifyAssertion(a: Assertion): Promise<void> {
  const key = await importPublic(a.public, a.alg)
  await checkClientData(a)
  await checkAuthData(a.authenticatorData, a.rpId)
  const cdHash = await sha256(a.clientDataJSON)
  const signed = new Uint8Array(a.authenticatorData.length + cdHash.length)
  signed.set(a.authenticatorData)
  signed.set(cdHash, a.authenticatorData.length)
  if (!(await signatureHolds(a, key, signed))) {
    throw new SignedObjectError("signature", "the passkey's signature does not verify")
  }
}
