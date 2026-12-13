import { useState, type ReactNode } from "react"
import { TrustRefused, type AgentCard, type ConsoleApi, type HomesAnswer, type Operator } from "../api/types"
import { inviteEnvelope, ownerKeyEnvelope, spaced, text } from "../trust/build"
import { createKey, PasskeyError } from "../trust/passkey"
import { CLASSES, SignedObjectError } from "../trust/signedobj"
import { HOME_NAME, namesOf } from "./Homes"
import "./Homes.css"

/** The first release whose hosts read the carrier (#817 slice 4b): older hosts get no action. */
export const TRUST_FROM = "0.120.0"

/** `version` is at least `from` as x.y.z numbers; anything else (empty, a suffix) is not. */
export function versionAtLeast(version: string, from: string = TRUST_FROM): boolean {
  const a = /^(\d+)\.(\d+)\.(\d+)$/.exec(version), b = /^(\d+)\.(\d+)\.(\d+)$/.exec(from)
  if (a === null || b === null) return false
  for (let i = 1; i <= 3; i++) if (Number(a[i]) !== Number(b[i])) return Number(a[i]) > Number(b[i])
  return true
}

/** The homes (of `homes`) that have an agent on a host that reads the carrier, and those that do not. */
export function trustHomes(cards: AgentCard[] | undefined, homes: string[]): { ready: string[]; old: string[] } {
  const ready = homes.filter((h) => cards?.some((c) => c.home === h && versionAtLeast(c.version)) === true)
  return { ready, old: homes.filter((h) => !ready.includes(h)) }
}

/** What the person is told of a refusal or a failure; the server's own word is never guessed at. */
export function failureText(e: unknown): string {
  if (e instanceof TrustRefused) {
    return e.state === "login_stale" ? "Your login is older than 10 minutes: sign in again, then send."
      : e.state === "refused" ? "The bus refused it: you have no right to send for this home."
      : e.state === "not_operator" ? "Only an operator may send." : `Nothing was sent (${e.state}).`
  }
  if (e instanceof PasskeyError || e instanceof SignedObjectError) return e.message
  if (e instanceof DOMException && (e.name === "NotAllowedError" || e.name === "AbortError")) return "The gesture was cancelled."
  return e instanceof Error ? e.message : String(e)
}

/** The owner's key per home, kept in this browser only: the credential and the anchor the host pinned. */
export interface OwnerRecord { anchor: string; cred: string }
const KEY = (home: string): string => `cb.trust.owner.${home}`
export function loadOwner(home: string): OwnerRecord | null {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(home)) ?? "null") as Partial<OwnerRecord> | null
    return v && typeof v.anchor === "string" && typeof v.cred === "string" ? { anchor: v.anchor, cred: v.cred } : null
  } catch { return null }
}
const saveOwner = (home: string, r: OwnerRecord): void => { try { localStorage.setItem(KEY(home), JSON.stringify(r)) } catch { /* private mode */ } }

export const SENT_TEXT = "Sent. Whether the host takes it is the host's word: look at it with choirbus-trust there."
export const CODE_TEXT = "Give this code to the person outside the bus: in person or by phone, never in a post. It is shown once and kept nowhere."

const Field = ({ label, children }: { label: string; children: ReactNode }) =>
  <label className="homes-create__field">{label}{children}</label>

function Step({ title, children }: { title: string; children: ReactNode }) {
  return <section className="homes-add" aria-label={title}><h3 className="homes-add__title">{title}</h3>{children}</section>
}

function OwnerKeyStep({ api, homes, anchor }: { api: ConsoleApi; homes: string[]; anchor: string }) {
  const [home, setHome] = useState(homes[0] ?? "")
  const [host, setHost] = useState("")
  const [who, setWho] = useState(anchor)
  const [code, setCode] = useState("")
  const [label, setLabel] = useState("this browser")
  const [state, setState] = useState<string | null>(null)
  const ok = HOME_NAME.test(home) && host.trim() !== "" && who.trim() !== "" && code.replace(/[\s-]/g, "").length === 16
  const go = async (): Promise<void> => {
    setState("Waiting for your passkey…")
    try {
      const key = await createKey(location.hostname, who, label.trim() || "this browser")
      const raw = await ownerKeyEnvelope({ anchor: who.trim(), host: host.trim(), key, code, rp: location.hostname,
        origin: location.origin, now: Math.floor(Date.now() / 1000) })
      await api.trustSend({ home, side: "owner", envelope: text(raw) })
      saveOwner(home, { anchor: who.trim(), cred: key.cred })
      setCode("")
      setState(SENT_TEXT)
    } catch (e: unknown) { setState(failureText(e)) }
  }
  return (
    <Step title="Your key at a host">
      <p className="homes-note">Run choirbus-trust on the host; it prints the host's name, your anchor and a 16-character code. Enter them here, then make a passkey that pins you as the owner.</p>
      <div className="homes-create">
        <Field label="Home"><select value={home} onChange={(e) => { setHome(e.target.value) }}>{homes.map((h) => <option key={h}>{h}</option>)}</select></Field>
        <Field label="Host name"><input type="text" value={host} onChange={(e) => { setHost(e.target.value) }} /></Field>
        <Field label="Your anchor"><input type="text" value={who} onChange={(e) => { setWho(e.target.value) }} /></Field>
        <Field label="Code from the host"><input type="text" autoComplete="off" value={code} onChange={(e) => { setCode(e.target.value) }} /></Field>
        <Field label="Device label"><input type="text" value={label} onChange={(e) => { setLabel(e.target.value) }} /></Field>
        <button type="button" className="homes-primary" disabled={!ok} onClick={() => { void go() }}>Make passkey and send</button>
      </div>
      {state && <p className="homes-note" role="status">{state}</p>}
    </Step>
  )
}

function InviteStep({ api, homes }: { api: ConsoleApi; homes: string[] }) {
  const [home, setHome] = useState(homes[0] ?? "")
  const [person, setPerson] = useState("")
  const [days, setDays] = useState("30")
  const [classes, setClasses] = useState<string[]>([...CLASSES])
  const [state, setState] = useState<string | null>(null)
  const [code, setCode] = useState<string | null>(null)
  const owner = loadOwner(home)
  const n = Number(days)
  const ok = owner !== null && person.trim() !== "" && Number.isInteger(n) && n >= 1 && n <= 90 && classes.length > 0
  const go = async (): Promise<void> => {
    if (owner === null) return
    setCode(null)
    setState("Waiting for your passkey…")
    try {
      const made = await inviteEnvelope({ signer: owner.anchor, signerKey: owner.cred, person: namesOf(person)[0] ?? "",
        agents: [], homes: [home], classes, days: n, now: Math.floor(Date.now() / 1000), rp: location.hostname })
      await api.trustSend({ home, side: "owner", envelope: text(made.raw) })
      setCode(made.code)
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
      {owner === null && <p className="homes-note">Pin your key at a host of this home first (above): the invitation is signed with it.</p>}
      {state && <p className="homes-note" role="status">{state}</p>}
      {code && <p className="homes-note"><strong>{spaced(code)}</strong> — {CODE_TEXT}</p>}
    </Step>
  )
}

/** Trusted people by invitation (ADR-024, RT-6.52): the owner's key and the invitation. */
export function TrustPanel({ api, me, cards, homes }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; homes: string[]
}) {
  const { ready, old } = trustHomes(cards, homes)
  const stale = me.loginFreshUntil !== undefined && Date.now() >= me.loginFreshUntil
  return (
    <>
      {stale && (
        <div className="notice" role="alert">
          <span>Sending needs a login of at most 10 minutes. {me.freshLogin && <a href={me.freshLogin}>Sign in again</a>}</span>
        </div>
      )}
      {ready.length === 0
        ? <p className="homes-note">No agent of yours runs {TRUST_FROM} or later yet: only hosts of that release read an owner's key or an invitation.</p>
        : <><OwnerKeyStep api={api} homes={ready} anchor={me.username} /><InviteStep api={api} homes={ready} /></>}
      {ready.length > 0 && old.length > 0 && <p className="homes-note">Not offered for {old.join(", ")}: no agent there runs {TRUST_FROM} or later.</p>}
    </>
  )
}

/** "People your agents trust" in the Yours view (the canvas): an operator's own homes; the route
 * is for operators (RT-6.52 step 10b), so nobody else is shown an action it would refuse. */
export function TrustSection({ api, me, cards, data }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; data: HomesAnswer | null
}) {
  if (me.operator === false || data === null) return null
  return <TrustPanel api={api} me={me} cards={cards} homes={data.owned.map((h) => h.name)} />
}
