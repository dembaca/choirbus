// The signed permission verdict (ADR-022's amendment of 2026-12-23, points 2 and 3, #1380): what a person signs
// with their passkey to allow the one tool call a permission prompt asks for. The twin of `prompt_digest`,
// `split_prompt` and the kind `signed-verdict` in mcp/src/choirbus/signedobj.py, held to the same vectors
// (tests/vectors/signed-approval.json, `prompt_digests` and `verdicts`). The Asks page signs it (ui/PermissionPrompts.tsx).
import { APPROVAL_LIFE } from "./approvals"
import { envelope } from "./build"
import { sign } from "./passkey"
import { b64u, canonical, digest, SignedObjectError, V, type Bytes, type Json } from "./signedobj"

export const PROMPT_SALT_BYTES = 16 // exactly
export const PROMPT_MAX_BYTES = 4096 // the call and the description together, in UTF-8

/** A text's UTF-8 bytes. `TextEncoder` writes U+FFFD for an unpaired surrogate, so that two texts would get
 * one digest: such a text is refused. */
function utf8(text: string): Bytes {
  if (/\p{Cs}/u.test(text)) throw new SignedObjectError("encoding", "the prompt has no UTF-8 form")
  return new TextEncoder().encode(text)
}

/** The digest a verdict names: SHA-256 (lower-case hex) over the salt, the length of the call in bytes (4 bytes,
 * big-endian), the call and the description. The two texts are the ones the page draws. */
export async function promptDigest(salt: Bytes, call: string, description: string): Promise<string> {
  if (salt.length !== PROMPT_SALT_BYTES) throw new SignedObjectError("salt", `exactly ${PROMPT_SALT_BYTES} bytes are needed`)
  const first = utf8(call)
  const second = utf8(description)
  if (first.length + second.length > PROMPT_MAX_BYTES) throw new SignedObjectError("size", `more than ${PROMPT_MAX_BYTES} bytes`)
  const all = new Uint8Array(salt.length + 4 + first.length + second.length)
  all.set(salt)
  new DataView(all.buffer).setUint32(salt.length, first.length, false)
  all.set(first, salt.length + 4)
  all.set(second, salt.length + 4 + first.length)
  return digest(all)
}

const isBorder = (size: number, end: number): boolean => Number.isInteger(size) && size >= 0 && size <= end

/** [call, description] of a prompt's bytes as they travel, one after the other: the call is the first `callSize`
 * bytes. Refused: a border outside the bytes or inside a character, and bytes that are no UTF-8. */
export function splitPrompt(data: Bytes, callSize: number): [string, string] {
  if (!isBorder(callSize, data.length)) {
    throw new SignedObjectError("call-size", "the call's size does not fit the bytes")
  }
  // ignoreBOM keeps a byte order mark in the text; without it the page would draw and hash fewer bytes
  const read = (part: Bytes): string => new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(part)
  try {
    return [read(data.slice(0, callSize)), read(data.slice(callSize))]
  } catch {
    throw new SignedObjectError("encoding", "the call or the description is not UTF-8")
  }
}

export type VerdictIn = {
  home: string; agent: string; request: string; tool: string
  salt: Bytes; call: string; description: string // as drawn; the digest is made here, never taken from anyone
  anchor: string; key: string; now: number
}

/** The verdict's object (`kind: "signed-verdict"`): `allow` for this one call, ten minutes at most, `key` the
 * passkey's credential id. Always the class `host`: a session key never signs it. */
export async function verdictObject(i: VerdictIn): Promise<Record<string, Json>> {
  return {
    v: V, kind: "signed-verdict", home: i.home, agent: i.agent, request: i.request, tool: i.tool,
    digest: await promptDigest(i.salt, i.call, i.description), class: "host", behavior: "allow",
    signer: i.anchor, key: i.key, iat: i.now, exp: i.now + APPROVAL_LIFE,
    nonce: b64u(crypto.getRandomValues(new Uint8Array(16))),
  }
}

/** The `proof` of an `allow` (base64url of the verdict's envelope): one fresh gesture of the passkey `key`,
 * with user verification. Every allow takes it, whatever the host's level of signed approvals. */
export async function verdictProof(i: VerdictIn & { rp: string }): Promise<string> {
  const obj = await verdictObject(i)
  return b64u(await envelope(obj, { assertion: await sign(i.rp, i.key, canonical(obj)) }))
}

export const PROMPT_REF_PREFIX = "choirbus.permission.prompt_ref.v1:"

/** How a `deny` names its prompt: SHA-256 (hex) of the prefix and the 16 bytes of the salt. Never the salt
 * itself: the answer lies on a stream the home's agents read. */
export async function promptRef(salt: Bytes): Promise<string> {
  if (salt.length !== PROMPT_SALT_BYTES) throw new SignedObjectError("salt", `exactly ${PROMPT_SALT_BYTES} bytes are needed`)
  return digest(new Uint8Array([...new TextEncoder().encode(PROMPT_REF_PREFIX), ...salt]))
}
