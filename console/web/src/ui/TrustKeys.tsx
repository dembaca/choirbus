import { useState } from "react"
import type { ConsoleApi } from "../api/types"
import { keyAddedEnvelope } from "../trust/build"
import { createKey } from "../trust/passkey"
import { Field, failureText, loadKey, nowSec, recordAdded, sender, Step } from "./TrustParts"

/** Another key of the person's own (ADR-024 point 5): a security key or a phone, made here and signed in
 * by the key this browser holds. The host keeps it waiting until the person confirms it there. */
export function KeysStep({ api, homes, anchor }: { api: ConsoleApi; homes: string[]; anchor: string }) {
  const [pick, setPick] = useState(homes[0] ?? "")
  const [label, setLabel] = useState("")
  const [state, setState] = useState<string | null>(null)
  const home = homes.includes(pick) ? pick : homes[0]
  const signerKey = loadKey(anchor)?.cred ?? null
  if (home === undefined) return null
  const run = async (): Promise<void> => {
    if (signerKey === null) return
    setState("Waiting for the new key, then yours…")
    try {
      const fresh = await createKey(location.hostname, anchor, label.trim())
      await sender(api)(home, await keyAddedEnvelope({ signer: anchor, signerKey, key: fresh, now: nowSec(), rp: location.hostname }))
      recordAdded(anchor, home, { cred: fresh.cred, label: fresh.label })
      setState("Sent. The key stays waiting until you confirm it at the host with choirbus-trust confirm.")
    } catch (e: unknown) { setState(failureText(e)) }
  }
  return (
    <Step title="Add another key">
      <div className="homes-create">
        <Field label="Home"><select value={home} onChange={(e) => { setPick(e.target.value) }}>
          {homes.map((h) => <option key={h}>{h}</option>)}</select></Field>
        <Field label="Name of the new key (a device)"><input type="text" maxLength={64} value={label} onChange={(e) => { setLabel(e.target.value) }} /></Field>
        <button type="button" disabled={signerKey === null || label.trim() === ""} onClick={() => { void run() }}>Add key</button>
      </div>
      <p className="homes-note">A second key of your own (a security key, a phone) so that losing one device does not lock you out. Your current key signs it in; it works only after you confirm it at the host, in your own terminal.</p>
      {signerKey === null && <p className="homes-note">No key of yours is known in this browser: use the browser where you pinned it.</p>}
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}
