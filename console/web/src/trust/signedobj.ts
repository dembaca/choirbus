// The signed objects of ADR-024 and ADR-022 in the browser: the canonical bytes, the strict
// reader and the checks of a signature (RT-6.52). The TypeScript twin of
// mcp/src/choirbus/signedobj.py: the same rules, run against the same vectors
// (tests/vectors/signed-approval.json, ADR-022 point 3), so that a page signs what a host
// reads. Nothing here holds a key or reads a clock: the caller passes in what it needs.
//
// What the console signs is the host's to judge; this module is for the console to build the
// bytes a person signs (`encode`), to refuse what it would never send (`parse`), and to check
// what it is shown (a code key, a MAC, an assertion) before it publishes anything.
import { argon2id } from "hash-wasm"

export const V = 1
export const INT_MAX = Number.MAX_SAFE_INTEGER // 2^53 - 1, as the Python reader's
export const SKEW_SEC = 60
export const MAX_OBJECT_BYTES = 8 * 1024

export const ALGS = ["ES256", "EdDSA", "RS256"] as const
export type Alg = (typeof ALGS)[number]
export const CLASSES = ["approach", "effect", "host"] as const
export const KINDS = ["owner-key", "invitation", "acceptance", "key-added", "key-removed",
  "renewal", "removal", "withdrawal"] as const
export type Kind = (typeof KINDS)[number]

// Longest lives, in seconds (ADR-024 points 3 to 6).
export const OWNER_KEY_LIFE = 10 * 60
export const INVITATION_LIFE = 7 * 24 * 3600
export const KEY_ADDED_LIFE = 7 * 24 * 3600
export const TERM_MAX = 90 * 24 * 3600

// The code key's derivation: the constants of the vectors, as the host's.
export const CODE_LEN = 26
export const OWNER_CODE_LEN = 16
export const SALT_LEN = 16
export const ARGON2_ITERATIONS = 3
export const ARGON2_MEMORY_KIB = 65536
export const ARGON2_LANES = 1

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

/** The digest of an object's canonical bytes as an invitation names it: SHA-256, 64 lower-case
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

const isBytesOrEmpty = (maxlen = 1024): Check => (v) => {
  if (v !== "") isBytes(undefined, maxlen)(v)
}

const isHex64: Check = (v) => {
  if (typeof v !== "string" || !/^[0-9a-f]{64}$/.test(v)) {
    throw bad("a SHA-256 digest in 64 lower-case hex characters is needed")
  }
}

const isEnum = (...values: string[]): Check => (v) => {
  if (typeof v !== "string" || !values.includes(v)) throw bad(`one of ${values.join(", ")} is needed`)
}

const isList = (item: Check, lo: number, hi: number): Check => (v) => {
  if (!Array.isArray(v) || v.length < lo || v.length > hi) throw bad(`a list of ${lo} to ${hi} entries is needed`)
  v.forEach(item)
  if (new Set(v.map((x) => write(plain(x)))).size !== v.length) throw bad("an entry twice")
}

type Schema = Record<string, Check>

function fit(v: unknown, schema: Schema): void {
  if (typeof v !== "object" || v === null || Array.isArray(v)) throw bad("an object is needed")
  const have = Object.keys(v)
  const extra = have.filter((k) => !Object.hasOwn(schema, k)).sort()
  if (extra.length > 0) throw bad(`a key the kind does not have: ${extra[0]}`)
  const missing = Object.keys(schema).filter((k) => !have.includes(k)).sort()
  if (missing.length > 0) throw bad(`a key is missing: ${missing[0]}`)
  for (const [k, check] of Object.entries(schema)) check((v as Record<string, unknown>)[k])
}

const isObj = (schema: Schema): Check => (v) => fit(v, schema)

const ANCHOR = isStr(128)
const NAME = isStr(128)
// A key as a pin holds it (ADR-024 point 1): the credential's id, its public key as SPKI, the
// algorithm and the device label.
const KEY = isObj({ cred: isBytes(undefined, 1024), pub: isBytes(undefined, 1024),
  alg: isEnum(...ALGS), label: isStr(64) })
const TIMES: Schema = { iat: isInt(), exp: isInt(), nonce: isBytes(16) }
const CLASS_LIST = isList(isEnum(...CLASSES), 1, 3)
const SIGNER_KEY = isBytes(undefined, 1024)

export const SCHEMAS: Record<Kind, Schema> = {
  "owner-key": { anchor: ANCHOR, host: NAME, key: KEY, rp: isStr(253), origin: isStr(256), ...TIMES },
  invitation: { signer: ANCHOR, signer_key: SIGNER_KEY, person: ANCHOR, agents: isList(NAME, 0, 32),
    homes: isList(NAME, 0, 32), classes: CLASS_LIST, until: isInt(), salt: isBytes(SALT_LEN),
    code_key: isBytes(32), class: isEnum("host"), action: isEnum("trust"), ...TIMES },
  acceptance: { invitation: isHex64, signer: ANCHOR, key: KEY, ...TIMES },
  "key-added": { signer: ANCHOR, signer_key: SIGNER_KEY, key: KEY, ...TIMES },
  "key-removed": { signer: ANCHOR, signer_key: SIGNER_KEY, target: isBytes(undefined, 1024), ...TIMES },
  renewal: { signer: ANCHOR, signer_key: SIGNER_KEY, persons: isList(ANCHOR, 1, 64), until: isInt(),
    class: isEnum("host"), action: isEnum("trust"), ...TIMES },
  removal: { signer: ANCHOR, signer_key: SIGNER_KEY, person: ANCHOR, target: isBytesOrEmpty(),
    class: isEnum("host"), action: isEnum("trust"), ...TIMES },
  withdrawal: { signer: ANCHOR, signer_key: SIGNER_KEY, ...TIMES },
}

/** The longest life of each kind's `exp` after its `iat` (points 3 to 7). */
export const LIFE: Record<Kind, number> = {
  "owner-key": OWNER_KEY_LIFE, invitation: INVITATION_LIFE, acceptance: INVITATION_LIFE,
  "key-added": KEY_ADDED_LIFE, "key-removed": KEY_ADDED_LIFE, renewal: KEY_ADDED_LIFE,
  removal: KEY_ADDED_LIFE, withdrawal: KEY_ADDED_LIFE,
}

export type SignedObject = { v: 1; kind: Kind; iat: number; exp: number; nonce: string } & Record<string, Json>

/** The kind of an object that has the shape of one of ADR-024's: `v` 1, a known `kind` and
 * exactly its keys with their types. Fails closed on anything else. */
export function checkObject(obj: unknown): Kind {
  if (typeof obj !== "object" || obj === null || Array.isArray(obj)) throw bad("an object is needed")
  const o = obj as Record<string, unknown>
  if (o.v !== V) throw new SignedObjectError("version", "an unknown v")
  const kind = o.kind
  if (typeof kind !== "string" || !Object.hasOwn(SCHEMAS, kind)) throw new SignedObjectError("kind", "an unknown kind")
  const body = Object.fromEntries(Object.entries(o).filter(([k]) => k !== "v" && k !== "kind"))
  fit(body, SCHEMAS[kind as Kind])
  const iat = o.iat as number
  const exp = o.exp as number
  if (exp <= iat || exp - iat > LIFE[kind as Kind]) {
    throw new SignedObjectError("life", "exp must be after iat and within the kind's longest life")
  }
  if (kind === "invitation") {
    if ((o.agents as unknown[]).length === 0 && (o.homes as unknown[]).length === 0) {
      throw bad("an invitation names an agent or a home")
    }
    const until = o.until as number
    if (!(iat < until && until <= iat + TERM_MAX)) {
      throw new SignedObjectError("term", "until must be after iat and at most 90 days after it")
    }
  }
  return kind as Kind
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

// --- the code, its key and the owner-key's MAC -------------------------------------------

/** A code as the person typed it: spaces and hyphens dropped, upper case. */
export function normaliseCode(code: string, length: number): string {
  const text = code.replace(/[\s-]/g, "").toUpperCase()
  if (text.length !== length || !/^[A-Z2-7]+$/.test(text)) {
    throw new SignedObjectError("code", `${length} characters of A-Z and 2-7 are needed`)
  }
  return text
}

// PKCS#8 of an Ed25519 key is this prefix and the 32-byte seed: WebCrypto derives the public
// half from nothing else.
const ED25519_PKCS8 = Uint8Array.from([0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b,
  0x65, 0x70, 0x04, 0x22, 0x04, 0x20])

/** (seed, public key) of the code key of an invitation (ADR-024 point 4): Argon2id over the
 * code and the salt, 32 bytes, as the seed of an Ed25519 key. */
export async function deriveCodeKey(code: string, salt: Bytes): Promise<{ seed: Bytes; pub: Bytes }> {
  const text = normaliseCode(code, CODE_LEN)
  if (salt.length !== SALT_LEN) throw new SignedObjectError("salt", `${SALT_LEN} bytes are needed`)
  const seed = await argon2id({ password: text, salt, parallelism: ARGON2_LANES, iterations: ARGON2_ITERATIONS,
    memorySize: ARGON2_MEMORY_KIB, hashLength: 32, outputType: "binary" })
  const pkcs8 = new Uint8Array(ED25519_PKCS8.length + 32)
  pkcs8.set(ED25519_PKCS8)
  pkcs8.set(seed, ED25519_PKCS8.length)
  let jwk: JsonWebKey
  try {
    const key = await crypto.subtle.importKey("pkcs8", pkcs8, { name: "Ed25519" }, true, ["sign"])
    jwk = await crypto.subtle.exportKey("jwk", key)
  } catch {
    throw new SignedObjectError("unsupported", "this browser has no Ed25519")
  }
  if (typeof jwk.x !== "string") throw new SignedObjectError("key", "no public half")
  return { seed: new Uint8Array(seed), pub: unb64u(jwk.x) }
}

/** The code key's signature over an acceptance's bytes (point 4.2): what the person who knows the
 * code makes, from the seed `deriveCodeKey` gives. */
export async function signEd25519(seed: Bytes, message: Bytes): Promise<Bytes> {
  const pkcs8 = new Uint8Array(ED25519_PKCS8.length + seed.length)
  pkcs8.set(ED25519_PKCS8)
  pkcs8.set(seed, ED25519_PKCS8.length)
  try {
    const key = await crypto.subtle.importKey("pkcs8", pkcs8, { name: "Ed25519" }, false, ["sign"])
    return new Uint8Array(await crypto.subtle.sign({ name: "Ed25519" }, key, message))
  } catch {
    throw new SignedObjectError("unsupported", "this browser has no Ed25519")
  }
}

/** The code key's signature over an acceptance's bytes (point 4.2). */
export async function verifyEd25519(pub: Bytes, message: Bytes, signature: Bytes): Promise<void> {
  let ok = false
  try {
    const key = await crypto.subtle.importKey("raw", pub, { name: "Ed25519" }, false, ["verify"])
    ok = await crypto.subtle.verify({ name: "Ed25519" }, key, signature, message)
  } catch {
    ok = false
  }
  if (!ok) throw new SignedObjectError("signature", "the code key's signature does not verify")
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
