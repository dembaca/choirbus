// The proof an answer from the console carries (RT-6.56, ADR-022 point 2): for an ask of class
// `effect` a click, signed by the session key whose certificate one passkey gesture made (at most
// 8 hours, then a new gesture); for class `host` a gesture of the person's passkey over this one
// approval. A refusal (the "no" of a go / no-go ask) and an `approach` ask carry none, and an ask
// without a class (card v2: a host before 0.125.0, which would drop an answer with a proof) gets
// none and asks for no gesture. The page decides nothing about what counts: the host checks.
import type { AnswerChoice, Ask } from "../api/types"
import { certificateEnvelope, effectApprovalEnvelope, hostApprovalEnvelope, HOMES_MAX, makeSessionKey, sessionKeyId,
  SESSION_LIFE, type ApprovalIn } from "./approvals"
import { liveSession, type SessionStore } from "./sessionStore"
import { b64u } from "./signedobj"

/** What signing needs of the person: their anchor, the relying party id of their keys, the
 * credential ids the login service lists for them, and where the session key is kept. */
export interface Signing {
  anchor: string
  rp: string
  keys: readonly string[]
  store: SessionStore
  /** The homes a new certificate names (the homes of the asks the page shows); the ask's own is added. */
  homes: readonly string[]
  now?: () => number
}

/** Whether `choice` on `ask` needs a signed approval: an ask of class `effect` or `host` (card v3),
 * and every choice but the refusal. The refusal is the second answer only of an ask whose answers
 * are none or exactly go and no-go, as the host's `asks.go_no_go` reads them (ADR-022 point 2);
 * of other alternatives each one is signed. */
export function needsProof(ask: Pick<Ask, "typed" | "answers">, choice: AnswerChoice): boolean {
  const cls = ask.typed?.class
  if (cls !== "effect" && cls !== "host") return false
  return !isRefusal(ask.answers, choice)
}

/** The plain "no" of a go / no-go ask, which is signed in no class (ADR-022 point 2). */
function isRefusal(given: readonly string[] | undefined, choice: AnswerChoice): boolean {
  const answers = (given ?? []).map((a) => a.trim().toLowerCase())
  const goNoGo = answers.length === 0 || (answers.length === 2 && answers[0] === "go" && answers[1] === "no-go")
  return choice === "no" && goNoGo
}

/** Whether `choice` waits for the ask's class (#1767): the server has not read the ask's card yet, so
 * it may be one a yes is signed for. The refusal never is, so it does not wait. */
export function awaitsClass(ask: Pick<Ask, "classPending" | "answers">, choice: AnswerChoice): boolean {
  return ask.classPending === true && !isRefusal(ask.answers, choice)
}

/** What a yes signs, as the person sees it beside the buttons (ADR-021: the console shows them;
 * ADR-022: what is shown is what is signed): exactly the fields `approvalIn` puts into the object. */
export function signedFields(ask: Pick<Ask, "typed">): [string, string][] {
  const t = ask.typed
  if (t === undefined || (t.class !== "effect" && t.class !== "host")) return []
  return [["class", t.class], ["action", t.action], ["object", t.object], ["scope", t.scope], ["agent", t.agent]]
}

const seconds = (s: Signing): number => (s.now ?? (() => Math.floor(Date.now() / 1000)))()

/** What an approval is for: the ask, the choice on it and the card hash the pick was made on. */
export interface ApprovalFor { ask: Ask; choice: AnswerChoice; card: string }

function approvalIn({ ask, choice, card }: ApprovalFor, s: Signing, key: string, now: number): ApprovalIn {
  const t = ask.typed
  if (t === undefined) throw new Error("an ask without a class takes no signed approval")
  return { ask: ask.id, agent: t.agent, card, class: t.class, action: t.action, object: t.object, scope: t.scope,
           answer: choice, anchor: s.anchor, key, now }
}

/** The homes a new certificate names: the ask's own first, then the others, at most HOMES_MAX. */
export function certHomes(home: string, homes: readonly string[]): string[] {
  return [home, ...homes.filter((h) => h !== home)].filter((h, i, all) => all.indexOf(h) === i).slice(0, HOMES_MAX)
}

/** The session key for `home`: the stored one while it holds and names the home, else a new one whose
 * certificate one gesture of any of the person's passkeys signs. */
async function sessionFor(s: Signing, home: string, now: number) {
  const live = await liveSession(s.store, s.anchor, now)
  // a key removed from the list since the certificate: the host no longer takes it, so a new one
  const listed = live !== null && (live.keys ?? []).every((k) => s.keys.includes(k))
  if (live !== null && listed && (live.homes ?? []).includes(home)) return live
  const { pair, spki } = await makeSessionKey()
  const homes = certHomes(home, s.homes)
  const certificate = await certificateEnvelope({ anchor: s.anchor, signerCred: s.keys, spki, homes, rp: s.rp, now })
  const rec = { pair, certificate, exp: now + SESSION_LIFE, id: await sessionKeyId(spki), homes, keys: [...s.keys] }
  await s.store.save(s.anchor, rec)
  return rec
}

/** The `proof` for `choice` on `ask` (base64url of the approval's envelope), or null when it needs
 * none. `card` is the card hash the pick was made on; `hostKey` the credential id that signs a
 * `host` approval (the approval names it, so the browser must hold that one). */
export async function proofFor(what: ApprovalFor, s: Signing, hostKey: string | null = null): Promise<string | null> {
  const { ask, choice } = what
  if (!needsProof(ask, choice)) return null
  if (s.keys.length === 0) throw new Error("no passkey is listed for you: add one on the Manage page, under \"Your Passkeys\"")
  const now = seconds(s)
  if (ask.typed?.class === "host") {
    const key = hostKey ?? s.keys[0] ?? ""
    return b64u(await hostApprovalEnvelope({ ...approvalIn(what, s, key, now), rp: s.rp }))
  }
  const rec = await sessionFor(s, ask.home, now)
  return b64u(await effectApprovalEnvelope(approvalIn(what, s, rec.id, now), rec.pair.privateKey, rec.certificate))
}
