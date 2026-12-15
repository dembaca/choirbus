import { useState } from "react"
import type { ConsoleApi } from "../api/types"
import { keyRemovedEnvelope } from "../trust/build"
import { Field, failureText, keyTargets, loadAdded, markSent, nowSec, SENT_TEXT, signerKeyFor, Step } from "./TrustParts"
import { sender } from "./TrustPeople"

/** A lost key (ADR-024 point 5): another key of the same person takes it away, at once and without the owner's
 * yes. The key that signs is the one this browser holds for the home; the lost one is one this browser signed in
 * before, or a full credential id typed in. */
export function LostKeyStep({ api, owned, member, anchor }: { api: ConsoleApi; owned: string[]; member: string[]; anchor: string }) {
  const options = keyTargets(owned, member)
  const [pick, setPick] = useState("0")
  const [lost, setLost] = useState("")
  const [typed, setTyped] = useState("")
  const [state, setState] = useState<string | null>(null)
  const [, bump] = useState(0)
  const target = options[Number(pick)]
  const signerKey = signerKeyFor(target, anchor)
  if (options.length === 0) return null
  const known = loadAdded(anchor, target?.home ?? "", target?.side ?? "owner").filter((k) => k.cred !== signerKey)
  const gone = typed.trim() !== "" ? typed.trim() : lost // each field clears the other, so only one is ever set
  const run = async (): Promise<void> => {
    if (signerKey === null || target === undefined || gone === "") return
    setState("Waiting for your passkey…")
    try {
      await sender(api)(target.home, target.side, await keyRemovedEnvelope({ signer: anchor, signerKey, target: gone, now: nowSec(), rp: location.hostname }))
      markSent(anchor, target.home, target.side, gone)
      setLost("")
      setTyped("")
      bump((n) => n + 1)
      setState(SENT_TEXT)
    } catch (e: unknown) { setState(failureText(e)) }
  }
  return (
    <Step title="Remove a lost key">
      <div className="homes-create">
        <Field label="Home"><select value={pick} onChange={(e) => { setPick(e.target.value); setLost(""); setTyped("") }}>
          {options.map((o, n) => <option key={o.home + o.side} value={String(n)}>{o.home}</option>)}</select></Field>
        {known.length > 0 && (
          <Field label="Key added from this browser"><select value={lost} onChange={(e) => { setLost(e.target.value); setTyped("") }}>
            <option value="">choose…</option>{known.map((k) => <option key={k.cred} value={k.cred}>{k.sent === true ? `${k.label} (removal sent)` : k.label}</option>)}</select></Field>
        )}
        <Field label="Or its full credential id"><input type="text" autoComplete="off" value={typed} onChange={(e) => { setTyped(e.target.value); setLost("") }} /></Field>
        <button type="button" className="homes-danger" disabled={signerKey === null || gone === "" || gone === signerKey} onClick={() => { void run() }}>Remove key</button>
      </div>
      <p className="homes-note">Another key of yours takes it away and the host acts at once, without the owner's yes. The key that signs is the one this browser holds for the home; a key does not remove itself. A key that is still pending (added, not yet confirmed by the owner) is not pinned, so the host refuses its removal. The host's own list shows only the start of an id: type the whole id only if you have it.</p>
      {signerKey === null && <p className="homes-note">No key of yours for this home is known in this browser: use the browser where you pinned or accepted with it.</p>}
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}
