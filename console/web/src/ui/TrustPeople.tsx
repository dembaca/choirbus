import { useState } from "react"
import type { ConsoleApi } from "../api/types"
import { acceptEnvelope, removalEnvelope, renewalEnvelope, withdrawalEnvelope } from "../trust/build"
import { createKey } from "../trust/passkey"
import { Field, failureText, loadMember, loadOwner, nowSec, saveMember, SENT_TEXT, Step } from "./TrustParts"
import { HOME_NAME, namesOf } from "./Homes"

type Home = { api: ConsoleApi; homes: string[] }
type Send = (home: string, side: "owner" | "in", raw: Uint8Array) => Promise<void>

const sender = (api: ConsoleApi): Send => (home, side, raw) =>
  api.trustSend({ home, side, envelope: new TextDecoder().decode(raw) })

/** Renew or take away people's trust (ADR-024 points 6 and 7), signed with the owner's key. */
function KeepStep({ api, homes }: Home) {
  const [home, setHome] = useState(homes[0] ?? "")
  const [who, setWho] = useState("")
  const [days, setDays] = useState("30")
  const [state, setState] = useState<string | null>(null)
  const owner = loadOwner(home)
  const persons = namesOf(who)
  const n = Number(days)
  const run = async (make: (o: { anchor: string; cred: string }) => Promise<Uint8Array>): Promise<void> => {
    if (owner === null) return
    setState("Waiting for your passkey…")
    try {
      await sender(api)(home, "owner", await make(owner))
      setState(SENT_TEXT)
    } catch (e: unknown) { setState(failureText(e)) }
  }
  const base = (o: { anchor: string; cred: string }) => ({ signer: o.anchor, signerKey: o.cred, now: nowSec(), rp: location.hostname })
  return (
    <Step title="Renew or take away">
      <div className="homes-create">
        <Field label="Home"><select value={home} onChange={(e) => { setHome(e.target.value) }}>{homes.map((h) => <option key={h}>{h}</option>)}</select></Field>
        <Field label="People's anchors"><input type="text" value={who} onChange={(e) => { setWho(e.target.value) }} /></Field>
        <Field label="Renew for days (1 to 90)"><input type="text" inputMode="numeric" value={days} onChange={(e) => { setDays(e.target.value) }} /></Field>
        <button type="button" disabled={owner === null || persons.length === 0 || !(n >= 1 && n <= 90)}
          onClick={() => { void run((o) => renewalEnvelope({ ...base(o), persons, days: n })) }}>Renew</button>
        <button type="button" className="homes-danger" disabled={owner === null || persons.length !== 1}
          onClick={() => { void run((o) => removalEnvelope({ ...base(o), person: persons[0] ?? "", target: "" })) }}>Take away</button>
      </div>
      <p className="homes-note">A renewal reaches at most 90 days after the person's last confirmation at the host; past that only choirbus-trust there extends it. Taking away acts at once, one person at a time.</p>
      {owner === null && <p className="homes-note">Pin your key at a host of this home first: these are signed with it.</p>}
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}

/** The person's side: paste the invitation and the code, make a passkey, send the acceptance. */
function AcceptStep({ api, homes }: Home) {
  const [home, setHome] = useState(homes[0] ?? "")
  const [invitation, setInvitation] = useState("")
  const [code, setCode] = useState("")
  const [who, setWho] = useState("")
  const [label, setLabel] = useState("this browser")
  const [state, setState] = useState<string | null>(null)
  const ok = HOME_NAME.test(home) && invitation.trim() !== "" && who.trim() !== "" && code.replace(/[\s-]/g, "").length === 26
  const go = async (): Promise<void> => {
    setState("Waiting for your passkey…")
    try {
      const key = await createKey(location.hostname, who, label.trim() || "this browser")
      const raw = await acceptEnvelope({ invitation: invitation.trim(), code, person: who.trim(), key, now: nowSec(), rp: location.hostname })
      await sender(api)(home, "in", raw)
      saveMember(home, { anchor: who.trim(), cred: key.cred })
      setCode("")
      setState(SENT_TEXT + " The owner confirms you there.")
    } catch (e: unknown) { setState(failureText(e)) }
  }
  return (
    <Step title="Accept an invitation">
      <p className="homes-note">Paste the invitation text you were handed and the code that came another way, then make a passkey of your own.</p>
      <div className="homes-create">
        <Field label="Home"><select value={home} onChange={(e) => { setHome(e.target.value) }}>{homes.map((h) => <option key={h}>{h}</option>)}</select></Field>
        <Field label="Your anchor"><input type="text" value={who} onChange={(e) => { setWho(e.target.value) }} /></Field>
        <Field label="Code"><input type="text" autoComplete="off" value={code} onChange={(e) => { setCode(e.target.value) }} /></Field>
        <Field label="Device label"><input type="text" value={label} onChange={(e) => { setLabel(e.target.value) }} /></Field>
      </div>
      <textarea rows={3} className="homes-wide" aria-label="Invitation text" value={invitation} onChange={(e) => { setInvitation(e.target.value) }} />
      <div><button type="button" className="homes-primary" disabled={!ok} onClick={() => { void go() }}>Make passkey and accept</button></div>
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}

/** Leaving: a withdrawal signed with the key this browser made when it accepted. */
function LeaveStep({ api, homes }: Home) {
  const [state, setState] = useState<string | null>(null)
  const mine = homes.filter((h) => loadMember(h) !== null)
  if (mine.length === 0) return null
  const leave = async (home: string): Promise<void> => {
    const m = loadMember(home)
    if (m === null) return
    setState("Waiting for your passkey…")
    try {
      await sender(api)(home, "in", await withdrawalEnvelope({ signer: m.anchor, signerKey: m.cred, now: nowSec(), rp: location.hostname }))
      setState(SENT_TEXT)
    } catch (e: unknown) { setState(failureText(e)) }
  }
  return (
    <Step title="Leave">
      <div className="homes-create">
        {mine.map((h) => <button key={h} type="button" className="homes-danger" onClick={() => { void leave(h) }}>Withdraw from {h}</button>)}
      </div>
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}


/** The rest of the trust actions (ADR-024, RT-6.52): keeping people's trust, accepting, leaving. */
export function TrustPeople({ api, homes }: Home) {
  return <><KeepStep api={api} homes={homes} /><AcceptStep api={api} homes={homes} /><LeaveStep api={api} homes={homes} /></>
}
