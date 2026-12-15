import { useState } from "react"
import { type AgentCard, type ConsoleApi, type HomesAnswer, type Operator } from "../api/types"
import { ownerKeyEnvelope, text } from "../trust/build"
import { createKey } from "../trust/passkey"
import { Field, failureText, loadKey, nowSec, saveKey, SENT_TEXT, Step, useNow, type StoredKey } from "./TrustParts"
import { KeysStep } from "./TrustKeys"
import { LostKeyStep } from "./TrustLostKey"
import { YourKeys } from "./YourKeys"
import { HOME_NAME } from "./Homes"
export { failureText } from "./TrustParts"
import "./Homes.css"

/** The first release whose hosts read the carrier (#817, RT-6.52 step 10b): older hosts get no action. */
export const TRUST_FROM = "0.120.0"

/** The first release whose hosts take signed approvals and read the key list record (RT-6.55): "Your keys"
 * shows only while an agent of the person's own runs it, and takes the place of the pages that need the host's terminal. */
export const KEYS_FROM = "0.125.0"

/** `version` is at least `from` as x.y.z numbers; anything else (empty, a suffix) is not. */
export function versionAtLeast(version: string, from: string = TRUST_FROM): boolean {
  const a = /^(\d+)\.(\d+)\.(\d+)$/.exec(version), b = /^(\d+)\.(\d+)\.(\d+)$/.exec(from)
  if (a === null || b === null) return false
  for (let i = 1; i <= 3; i++) if (Number(a[i]) !== Number(b[i])) return Number(a[i]) > Number(b[i])
  return true
}

/** The homes (of `homes`) with an agent of the person's own on a host that reads the carrier, and the rest. */
export function trustHomes(cards: AgentCard[] | undefined, homes: string[], person: string): { ready: string[]; old: string[] } {
  const ready = homes.filter((h) => cards?.some((c) => c.home === h && c.for === person && versionAtLeast(c.version)) === true)
  return { ready, old: homes.filter((h) => !ready.includes(h)) }
}

export const INIT_TEXT = "Usable once choirbus-trust init exists on the host (release 0.120.0): it prints the host's name and a 16-character code."

function OwnerKeyStep({ api, homes, anchor }: { api: ConsoleApi; homes: string[]; anchor: string }) {
  const [home, setHome] = useState(homes[0] ?? "")
  const [host, setHost] = useState("")
  const [code, setCode] = useState("")
  const [label, setLabel] = useState("this browser")
  const [again, setAgain] = useState(true)
  const [state, setState] = useState<string | null>(null)
  const have = loadKey(anchor)
  const reuse = have !== null && again
  const ok = HOME_NAME.test(home) && host.trim() !== "" && code.replace(/[\s-]/g, "").length === 16
  const go = async (): Promise<void> => {
    setState("Waiting for your passkey…")
    try {
      const key: StoredKey = reuse && have ? have : await createKey(location.hostname, anchor, label.trim() || "this browser")
      const raw = await ownerKeyEnvelope({ anchor, host: host.trim(), key, code, rp: location.hostname,
        origin: location.origin, now: nowSec() })
      await api.trustSend({ home, envelope: text(raw) })
      if (!reuse) saveKey(anchor, key) // only after the send went out
      setState(SENT_TEXT)
    } catch (e: unknown) { setState(failureText(e)) }
    setCode("")
  }
  return (
    <Step title="Your key at a host">
      <p className="homes-note">{INIT_TEXT} Your anchor comes from your login and cannot be edited; start the host's init with `--anchor` and this name if the host printed another.</p>
      <div className="homes-create">
        <Field label="Home"><select value={home} onChange={(e) => { setHome(e.target.value) }}>{homes.map((h) => <option key={h}>{h}</option>)}</select></Field>
        <Field label="Your anchor"><input type="text" value={anchor} readOnly /></Field>
        <Field label="Host name"><input type="text" value={host} onChange={(e) => { setHost(e.target.value) }} /></Field>
        <Field label="Code from the host"><input type="text" autoComplete="off" value={code} onChange={(e) => { setCode(e.target.value) }} /></Field>
        {!reuse && <Field label="Device label"><input type="text" value={label} onChange={(e) => { setLabel(e.target.value) }} /></Field>}
        {have !== null && (
          <label className="homes-create__check">
            <input type="checkbox" checked={again} onChange={(e) => { setAgain(e.target.checked) }} />use my passkey "{have.label}" again
          </label>
        )}
        <button type="button" className="homes-primary" disabled={!ok} onClick={() => { void go() }}>{reuse ? "Sign and send" : "Make passkey and send"}</button>
      </div>
      <p className="homes-note">One passkey can be pinned at every host of yours: what you sign later (another key, a lost key's removal) is judged only at hosts that pinned the key it was signed with.</p>
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}

/** A person's own key at the hosts of their agents (ADR-024, RT-6.52): the first key, another device, a
 * lost one. `homes` are the homes the person owns or belongs to; an operator is offered those where an agent
 * of their own runs a release that reads the carrier, a person outside the operators group (who sees no
 * agent cards) all of them, and the bus refuses a home where no agent of theirs runs. */
export function TrustPanel({ api, me, cards, homes }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; homes: string[]
}) {
  const now = useNow()
  const operator = me.operator !== false
  const { ready, old } = operator ? trustHomes(cards, homes, me.username) : { ready: homes, old: [] }
  const stale = me.loginFreshUntil !== undefined && now >= me.loginFreshUntil
  const anchor = me.anchor ?? ""
  // "Your keys" is for the person, not for a home: it shows while an agent of theirs runs KEYS_FROM, and the old
  // steps stay for the homes where no agent does (a host of 0.123.0 reads only the carrier).
  const keysHomes = operator ? homes.filter((h) => cards?.some((c) => c.home === h && c.for === me.username && versionAtLeast(c.version, KEYS_FROM)) === true) : []
  const yourKeys = keysHomes.length > 0 && anchor !== ""
  const legacy = ready.filter((h) => !keysHomes.includes(h))
  return (
    <>
      {stale && (
        <div className="notice" role="alert">
          <span>Sending needs a login of at most 10 minutes. {me.freshLogin && <a href={me.freshLogin}>Sign in again</a>}</span>
        </div>
      )}
      {anchor === "" && <p className="homes-note">Your login's anchor is not known yet: these actions wait for it.</p>}
      {yourKeys && <YourKeys api={api} anchor={anchor} {...(me.freshLogin ? { freshLogin: me.freshLogin } : {})} />}
      {yourKeys && legacy.length > 0 && <p className="homes-note">For the homes {legacy.join(", ")} (no agent of yours runs {KEYS_FROM} there) the steps below still send your key to the host's carrier.</p>}
      <HostSteps api={api} anchor={anchor} ready={ready} legacy={legacy} yourKeys={yourKeys} operator={operator} />
      {ready.length > 0 && old.length > 0 && <p className="homes-note">Not offered for {old.join(", ")}: no agent of yours there runs {TRUST_FROM} or later.</p>}
    </>
  )
}

/** The earlier steps (the owner-key, another device, a lost key) for the homes whose hosts read only the carrier. */
function HostSteps({ api, anchor, ready, legacy, yourKeys, operator }: {
  api: ConsoleApi; anchor: string; ready: string[]; legacy: string[]; yourKeys: boolean; operator: boolean
}) {
  if (anchor === "") return null
  if (ready.length === 0) {
    return yourKeys ? null : <p className="homes-note">No agent of yours runs {TRUST_FROM} or later yet: only hosts of that release read your key.</p>
  }
  return (
    <>
      {legacy.length > 0 && <><OwnerKeyStep api={api} homes={legacy} anchor={anchor} /><KeysStep api={api} homes={legacy} anchor={anchor} /><LostKeyStep api={api} homes={legacy} anchor={anchor} /></>}
      {!operator && <p className="homes-note">Choose a home in which an agent of yours runs {TRUST_FROM} or later: the bus refuses any other.</p>}
    </>
  )
}

/** The homes the key panes offer: the person's own and those they belong to, never a retired one (as the
 * "Add agent" choices): no host of a retired home reads a carrier any more. */
export function trustHomeNames(data: HomesAnswer): string[] {
  const live = [...data.owned.filter((h) => !h.retired), ...(data.member ?? []).filter((h) => h.state !== "retired")]
  return [...new Set(live.map((h) => h.name))]
}

/** "Your key at your agents' hosts" in the Yours view (the canvas): for the homes a person owns and those
 * they belong to (their agents may run in either). Shown to everyone with such a home, also outside the
 * operators group: the send then goes over the login service's send-only credential (RT-6.52 step 10a). */
export function TrustSection({ api, me, cards, data }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; data: HomesAnswer | null
}) {
  if (data === null) return null
  const homes = trustHomeNames(data)
  if (homes.length === 0) return null // nothing of theirs to send for
  return <TrustPanel api={api} me={me} cards={cards} homes={homes} />
}
