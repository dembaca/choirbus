import { useState } from "react"
import { type AgentCard, type ConsoleApi, type HomesAnswer, type Operator } from "../api/types"
import { inviteEnvelope, ownerKeyEnvelope, spaced, text } from "../trust/build"
import { createKey } from "../trust/passkey"
import { CLASSES } from "../trust/signedobj"
import { CODE_TEXT, Field, failureText, loadKey, nowSec, saveKey, SENT_TEXT, Step, useNow, type StoredKey } from "./TrustParts"
import { LostKeyStep } from "./TrustLostKey"
import { AcceptStep, KeysStep, LeaveStep, TrustPeople } from "./TrustPeople"
import { HOME_NAME, namesOf } from "./Homes"
export { failureText } from "./TrustParts"
import "./Homes.css"

/** The first release whose hosts read the carrier (#817, RT-6.52 step 10b): older hosts get no action. */
export const TRUST_FROM = "0.120.0"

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

/** The actions are behind a flag until the lab has run the whole chain (`init` exists since 0.120.0, #817): `?trust=1` or
 * `localStorage["cb.trust"] = "1"`. Without it the Manage page shows none of them (review of #976). */
export function trustOn(): boolean {
  try {
    return new URLSearchParams(location.search).get("trust") === "1" || localStorage.getItem("cb.trust") === "1"
  } catch { return false }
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
      await api.trustSend({ home, side: "owner", envelope: text(raw) })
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
      <p className="homes-note">One passkey can be pinned at every host: an invitation is judged only at hosts that pinned the key it was signed with.</p>
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}

function InviteStep({ api, homes, anchor }: { api: ConsoleApi; homes: string[]; anchor: string }) {
  const [home, setHome] = useState(homes[0] ?? "")
  const [person, setPerson] = useState("")
  const [days, setDays] = useState("30")
  const [classes, setClasses] = useState<string[]>([...CLASSES])
  const [state, setState] = useState<string | null>(null)
  const [code, setCode] = useState<string | null>(null)
  const [text_, setText] = useState("")
  const key = loadKey(anchor)
  const n = Number(days)
  const ok = key !== null && person.trim() !== "" && Number.isInteger(n) && n >= 1 && n <= 90 && classes.length > 0
  const go = async (): Promise<void> => {
    if (key === null) return
    setCode(null)
    setState("Waiting for your passkey…")
    try {
      const made = await inviteEnvelope({ signer: anchor, signerKey: key.cred, person: namesOf(person)[0] ?? "",
        agents: [], homes: [home], classes, days: n, now: nowSec(), rp: location.hostname })
      await api.trustSend({ home, side: "owner", envelope: text(made.raw) })
      setCode(made.code)
      setText(text(made.raw))
      setState(SENT_TEXT)
    } catch (e: unknown) { setState(failureText(e)) }
  }
  return (
    <Step title="People your agents trust: invite a person">
      <div className="homes-create">
        <Field label="Home"><select value={home} onChange={(e) => { setHome(e.target.value); setCode(null) }}>{homes.map((h) => <option key={h}>{h}</option>)}</select></Field>
        <Field label="Person's anchor"><input type="text" value={person} onChange={(e) => { setPerson(e.target.value) }} /></Field>
        <Field label="Days (1 to 90)"><input type="text" inputMode="numeric" value={days} onChange={(e) => { setDays(e.target.value) }} /></Field>
        {CLASSES.map((c) => (
          <label key={c} className="homes-create__check">
            <input type="checkbox" checked={classes.includes(c)}
              onChange={(e) => { setClasses(e.target.checked ? [...classes, c] : classes.filter((x) => x !== c)) }} />{c}
          </label>
        ))}
        <button type="button" className="homes-primary" disabled={!ok} onClick={() => { void go() }}>Sign and send</button>
      </div>
      {key === null && <p className="homes-note">Pin your key at a host first (above): the invitation is signed with it.</p>}
      {state && <p className="homes-note" role="status">{state}</p>}
      {code && (
        <>
          <p className="homes-note">Hand the person this invitation text:</p>
          <textarea readOnly rows={3} className="homes-wide" aria-label="Invitation text" value={text_} onFocus={(e) => { e.currentTarget.select() }} />
          <p className="homes-note"><strong>{spaced(code)}</strong> — {CODE_TEXT}</p>
        </>
      )}
    </Step>
  )
}

/** Trusted people by invitation (ADR-024, RT-6.52): the owner's key and the invitation. */
export function TrustPanel({ api, me, cards, homes, member = [] }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; homes: string[]; member?: string[]
}) {
  const now = useNow()
  const { ready, old } = trustHomes(cards, homes, me.username)
  const stale = me.loginFreshUntil !== undefined && now >= me.loginFreshUntil
  const anchor = me.anchor ?? ""
  // a person outside the operators group sees no agent cards, so owns no step here: what they can do is the
  // member's side (accept, another key, leave), sent over the login service's send-only credential
  const owner = me.operator !== false
  return (
    <>
      {stale && (
        <div className="notice" role="alert">
          <span>Sending needs a login of at most 10 minutes. {me.freshLogin && <a href={me.freshLogin}>Sign in again</a>}</span>
        </div>
      )}
      {anchor === "" && <p className="homes-note">Your login's anchor is not known yet: these actions wait for it.</p>}
      {anchor !== "" && ready.length === 0 && owner
        ? <p className="homes-note">No agent of yours runs {TRUST_FROM} or later yet: only hosts of that release read an owner's key or an invitation.</p>
        : anchor !== "" && owner && <><OwnerKeyStep api={api} homes={ready} anchor={anchor} /><InviteStep api={api} homes={ready} anchor={anchor} /><TrustPeople api={api} homes={ready} anchor={anchor} /></>}
      {anchor !== "" && <><KeysStep api={api} owned={ready} member={member.filter((h) => !homes.includes(h))} anchor={anchor} /><LostKeyStep api={api} owned={ready} member={member.filter((h) => !homes.includes(h))} anchor={anchor} /><AcceptStep api={api} anchor={anchor} /><LeaveStep api={api} homes={member} anchor={anchor} /></>}
      {ready.length > 0 && old.length > 0 && <p className="homes-note">Not offered for {old.join(", ")}: no agent of yours there runs {TRUST_FROM} or later.</p>}
    </>
  )
}

/** "People your agents trust" in the Yours view (the canvas), behind the flag: an operator's own homes and
 * the homes they are a member of; a person outside the operators group only the member's side, and only
 * when they are a member somewhere (RT-6.52 steps 10a and 10c: the send-only credential). */
export function TrustSection({ api, me, cards, data }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; data: HomesAnswer | null
}) {
  if (data === null || !trustOn()) return null
  const member = (data.member ?? []).map((h) => h.name)
  if (me.operator === false && member.length === 0) return null // nothing of theirs to send for
  return <TrustPanel api={api} me={me} cards={cards} homes={me.operator === false ? [] : data.owned.map((h) => h.name)} member={member} />
}
