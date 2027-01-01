import type { ReactElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { AgentCard, HomesAnswer, Operator } from "../api/types"
import { AddAgent, TabBody, WaitingLine, cloudBlock, copyText, envLines, homeChoices, joinBlock, waitingFor, vibeClone, vibeSettings, type Choice, type TabId } from "./AddAgent"

const NOOP = () => {}
const JOIN = {
  url: "https://c.example/join?owner=ann", record: "_choirbus.c.example",
  commands: ["export CB_JOIN_URL='https://c.example/join?owner=ann'", "export CB_RESPONSIBLE_HUMAN='ann'"],
  base: "https://c.example", owner: "ann",
}
const me = (join: Partial<typeof JOIN> & { release?: string | null; marketplace?: string | null; marketplace_name?: string } | null = {
  release: "v0.116.0", marketplace: "https://c.example/marketplace.json" }): Operator => ({
  username: "ann", displayName: "ann", groups: [], build: { version: null, revision: null },
  join: join === null ? null : { ...JOIN, ...join },
})
const homes = (): HomesAnswer => ({
  owned: [{ name: "alpha", owner: "u", public: false }, { name: "gone", owner: "u", public: false, retired: true },
    { name: "nojoin", owner: "u", public: false }],
  offered: [], names: {}, join: {
    alpha: { url: "https://c.example/join?home=alpha&owner=ann", record: null, commands: ["alpha-cmd"] },
    gone: { url: "https://c.example/join?home=gone", record: null, commands: [] },
  },
} as unknown as HomesAnswer)
const card = (over: Partial<AgentCard> = {}): AgentCard =>
  ({ name: "a1", displayName: "bot-a1", home: "alpha", state: "idle", for: "ann", ...over }) as AgentCard
const html = (el: ReactElement) => renderToStaticMarkup(el)
const drawer = (o: { me?: Operator; homes?: HomesAnswer | null; cards?: AgentCard[]; home?: string } = {}) =>
  html(<AddAgent me={o.me ?? me()} homes={o.homes === undefined ? homes() : o.homes} cards={o.cards} home={o.home} onClose={NOOP} />)
const choice = (over: Partial<Choice> = {}): Choice =>
  ({ key: "alpha", label: "alpha", channel: "alpha", entry: { url: "u", record: null, commands: [] }, ...over })

describe("the home choices", () => {
  it("lists the default home and own homes with a join, not retired ones", () => {
    expect(homeChoices(me(), homes()).map((c) => c.label)).toEqual(["the default home", "alpha"])
    expect(homeChoices(me(null), homes()).map((c) => c.label)).toEqual(["alpha"])
    expect(homeChoices(me(), null).map((c) => c.label)).toEqual(["the default home"])
  })
  it("lists the homes of other people after the own ones, retired ones left out", () => {
    const url = (h: string) => ({ url: `https://c.example/join/${h}?owner=ann`, record: null, commands: [] })
    const h = { ...homes(), names: { "u-eve": "eve" }, member: [
      { name: "team", owner: "u-eve", state: "active" }, { name: "paused", owner: "u-unnamed", state: "halted" },
      { name: "over", owner: "u-eve", state: "retired" }, { name: "nourl", owner: "u-eve", state: "active" },
    ] } as HomesAnswer
    Object.assign(h.join, { team: url("team"), paused: url("paused"), over: url("over") })
    expect(homeChoices(me(), h).map((c) => [c.label, c.owner])).toEqual([["the default home", undefined],
      ["alpha", undefined], ["team", "eve"], ["paused", undefined]])
    const d = drawer({ homes: h, home: "team" })
    expect(d).toContain("<option value=\"team\" selected=\"\">team (owner eve)</option>")
    expect(d).toContain("<option value=\"paused\">paused</option>")
    // ?owner= is the person joining, not the home's owner
    expect(d).toContain("export CB_JOIN_URL=&#x27;https://c.example/join/team?owner=ann&#x27;")
    expect(d).toContain("Waiting for your agent in team")
  })
  it("says so when there is none", () => {
    const out = drawer({ me: me(null), homes: null })
    expect(out).toContain("No home to add agents to yet: make one on the Manage page.")
    expect(out).not.toContain("<select")
  })
  it("the preselected home gives its join lines", () => {
    const d = drawer({ home: "" })
    expect(d).toContain("export CB_JOIN_URL=&#x27;https://c.example/join?owner=ann&#x27;")
    expect(d).toContain("<option value=\"\" selected=\"\">the default home</option>")
    const a = drawer({ home: "alpha" })
    expect(a).toContain("export CB_JOIN_URL=&#x27;https://c.example/join?home=alpha&amp;owner=ann&#x27;")
    expect(a).not.toContain("CB_RESPONSIBLE_HUMAN")   // Claude Code's tab: the URL names the owner
    expect(a).toContain("Waiting for your agent in alpha")
  })
})

describe("the drawer", () => {
  it("is a dialog with the home, the harnesses and the steps", () => {
    const d = drawer()
    expect(d).toContain('role="dialog"')
    expect(d).toContain('aria-label="Add an agent"')
    expect(d).toContain("Choose the home and your harness, then follow the steps.")
    for (const t of ["Claude Code", "OpenCode", ">pi<", ">Vibe<", "Cursor, Codex", "Cloud agent"]) expect(d).toContain(t)
    expect(d).toContain('role="tab" aria-selected="true"')
    expect(d).toContain('aria-label="Close"')
    expect(d).toContain("More on joining →")
  })
  it("names no host command and no variants (ADR-038 point 3)", () => {
    const tabs = (["claude", "opencode", "pi", "vibe", "mcp", "cloud"] as const).map((t) => html(<TabBody tab={t} me={me()} entry={JOIN} />))
    for (const d of [drawer(), ...tabs]) {
      for (const gone of ["choirbus join", "choirbus-trust", "--fingerprint", "uvx", "<details", "Quick try"]) {
        expect(d).not.toContain(gone)
      }
    }
  })
  it("never shows a fingerprint", () => {
    for (const d of [drawer(), drawer({ me: me({ release: null, marketplace: null }) })]) {
      expect(d).not.toMatch(/[0-9a-f]{64}/)
      expect(d).not.toMatch(/sha256:/)
    }
  })
})

describe("the tabs", () => {
  const body = (tab: TabId, who: Operator = me()) =>
    html(<TabBody tab={tab} me={who} entry={who.join ?? JOIN} />)
  const steps = (d: string) => d.match(/aria-label="Step \d"/g)?.length
  it("Claude Code: three steps, a terminal line each", () => {
    const withMp = body("claude")
    expect(steps(withMp)).toBe(3)
    expect(withMp).toContain("claude plugin marketplace add https://c.example/marketplace.json &amp;&amp; claude plugin install choirbus@choirbus")
    expect(withMp).toContain("export CB_JOIN_URL=&#x27;https://c.example/join?owner=ann&#x27;\n# export CB_SETTINGS_FINGERPRINT=")
    expect(withMp).not.toContain("CB_RESPONSIBLE_HUMAN")
    expect(withMp).toContain("# export CB_SETTINGS_FINGERPRINT=")
    expect(withMp).toContain("# export CB_OWNER_PIN=")
    expect(withMp).toContain("Your Passkeys")
    expect(withMp).toContain("~/.zshrc")
    // RT-6.57, ADR-038 point 2: the checked values protect only where the agent cannot write them
    expect(withMp).toContain("Claude Code in managed settings, others in corral&#x27;s fixed environment")
    expect(withMp).toContain("docs/join.md#checked-values")
    expect(withMp).toContain("Start claude in the project and type /choirbus:join")
    expect(withMp).toContain("<code>claude</code>")
    const without = body("claude", me({ release: null, marketplace: null }))
    expect(without).toContain("claude plugin marketplace add dembaca/choirbus")
  })
  it("OpenCode", () => {
    const o = body("opencode")
    expect(steps(o)).toBe(3)
    expect(o).toContain("opencode plugin add @choirbus/opencode@0.116.0")
    expect(o).toContain("type /choirbus-join")
    expect(o).toContain("<code>opencode</code>")
    expect(body("opencode", me({ release: null }))).toContain("opencode plugin add @choirbus/opencode<")
  })
  it("pi: the version from the release, or none, so the line runs in a shell", () => {
    expect(body("pi")).toContain("npm install --prefix ~/.pi/agent/choirbus @choirbus/pi@0.116.0")
    const bare = body("pi", me({ release: null }))
    expect(bare).toContain("@choirbus/pi &amp;&amp;")
    expect(bare).not.toContain("&lt;version&gt;")
    expect(body("pi")).toContain("ln -s ~/.pi/agent/choirbus/node_modules/@choirbus/pi/choirbus.ts ~/.pi/agent/extensions/choirbus.ts")
    expect(body("pi")).toContain("<code>pi</code>")
  })
  // #1370, RT-6.51 step 5: as hostjoin.keeps_code_out decides at the host
  const BLOCK = "export CB_JOIN_URL=&#x27;https://c.example/join?owner=ann&#x27;\n# export CB_SETTINGS_FINGERPRINT="
  const LINE = "<code>export CB_RESPONSIBLE_HUMAN=&#x27;ann&#x27;</code>"
  it("OpenCode and pi: the join URL alone, and where both lines are needed", () => {
    const o = body("opencode")
    expect(o).toContain(BLOCK)
    expect(o).toContain("Both lines are needed without OpenCode&#x27;s terminal UI (<code>opencode run</code>, the desktop app, "
      + `a cloud session): add ${LINE}.`)
    const p = body("pi")
    expect(p).toContain(BLOCK)
    expect(p).toContain(`Both lines are needed without pi&#x27;s UI (print or RPC mode, a cloud session): add ${LINE}.`)
    for (const d of [o, p]) expect(d).toContain("with the URL alone the session stays off the bus")
  })
  it("Cursor, Codex, and a cloud agent: both values and why", () => {
    for (const d of [body("mcp"), body("cloud")]) {
      expect(d).toContain("<code>CB_JOIN_URL=https://c.example/join?owner=ann\nCB_RESPONSIBLE_HUMAN=ann</code>")
      expect(d).toContain("Set both: here the login&#x27;s link and code reach you through the model")
      expect(d).toContain("without CB_RESPONSIBLE_HUMAN the session stays off the bus")
    }
  })
  it("Cursor and Codex: their pages, the block's env, and no slash command", () => {
    const m = body("mcp")
    expect(steps(m)).toBe(3)
    for (const page of ["cursor", "codex"]) expect(m).toContain(`/adapters/${page}.md"`)
    expect(m).not.toContain("/adapters/vibe.md")   // #1905: Vibe has its own tab
    expect(m).toContain("never in a file of the project")
    expect(m).not.toContain("type /choirbus")
    expect(m).not.toContain("export ")
  })
  it("Vibe: its own tab, four steps, the plugin instead of an MCP block (#1905)", () => {
    const v = body("vibe")
    expect(steps(v)).toBe(4)
    expect(v).toContain("git clone --branch v0.116.0 https://github.com/dembaca/choirbus /ABS/PATH/choirbus-vibe")
    expect(body("vibe", me({ release: null }))).toContain("git clone https://github.com/dembaca/choirbus /ABS/PATH/choirbus-vibe")
    expect(v).toContain("export CB_AGENT_HOMES=&#x27;&lt;home&gt;&#x27;")
    expect(v).toContain("export CB_JOIN_URL=&#x27;https://c.example/join?owner=ann&#x27;")
    expect(v).not.toContain("export CB_RESPONSIBLE_HUMAN")   // #1904: the installer asks for it itself
    expect(v).toContain("Is that you? [y/N]")
    expect(v).toContain(`/adapters/vibe.md"`)
    expect(v).toContain("scripts/vibe-plugin-install.sh --checkout &quot;$PWD&quot; --workspace /ABS/PATH/project")
    expect(v).toContain("cd /ABS/PATH/project &amp;&amp; vibe")
    expect(v).toContain("Trust folder")
    expect(v).toContain("Start vibe in the project, choose Trust folder and send a first message. If a login waits, type /choirbus-join")
    expect(v).not.toContain("CB_JOIN_URL=https")   // no MCP block: the settings are exports here
  })
  it("Vibe: the home from the picker, and every value quoted for the shell", () => {
    const v = html(<TabBody tab="vibe" me={me()} entry={homes().join.alpha} home="alpha" />)
    expect(v).toContain("export CB_AGENT_HOMES=&#x27;alpha&#x27;")
    const e = { url: "https://c/join/a", record: null, commands: [] }
    expect(vibeSettings(e, "o'b", "h'x")).toBe(
      "export CB_AGENT_HOMES='h'\\''x'\nexport CB_JOIN_URL='https://c/join/a'\nexport CB_RESPONSIBLE_HUMAN='o'\\''b'")
    expect(vibeSettings({ ...e, commands: ["export CB_JOIN_URL='u'", "export CB_AGENT_HOMES='mine'"] }, "o", "h"))
      .toBe("export CB_JOIN_URL='u'\nexport CB_AGENT_HOMES='mine'")
    expect(vibeClone(me({ release: "v1.2.3" }))).toContain("--branch v1.2.3")
  })
  it("keeps the owner's line where the URL names no owner", () => {
    const e = { url: "https://c/join/a", record: null, commands: [] }
    for (const tab of ["claude", "opencode", "pi"] as const) expect(joinBlock(tab, e, "b")).toContain("export CB_RESPONSIBLE_HUMAN='b'")
  })
  it("Cloud agent: the two settings without export, then /choirbus:join", () => {
    const c = body("cloud")
    expect(steps(c)).toBe(2)
    expect(c).toContain("CB_JOIN_URL=https://c.example/join?owner=ann\nCB_RESPONSIBLE_HUMAN=ann<")
    expect(c).toContain("CB_OWNER_PIN")
    expect(c).toContain("/choirbus:join")
  })
  it("builds the lines from the URL where the console sends none", () => {
    const e = { url: "https://c/join/a?owner=b", record: null, commands: [] }
    expect(envLines(e, "b")).toEqual(["export CB_JOIN_URL='https://c/join/a?owner=b'", "export CB_RESPONSIBLE_HUMAN='b'"])
    expect(joinBlock("claude", e, "b").split("\n")).toHaveLength(3)
    expect(envLines({ ...e, url: "https://c/join'x" }, "o'b")).toEqual(
      ["export CB_JOIN_URL='https://c/join'\\''x'", "export CB_RESPONSIBLE_HUMAN='o'\\''b'"])
    expect(cloudBlock(e, "b")).toBe("CB_JOIN_URL=https://c/join/a?owner=b\nCB_RESPONSIBLE_HUMAN=b")
  })
  it("installs from this console's marketplace by its own name, and the repo's as choirbus (#801)", () => {
    const named = body("claude", me({ release: "v0.116.0", marketplace: "https://c.example/marketplace.json", marketplace_name: "team-bus" }))
    expect(named).toContain("claude plugin install choirbus@team-bus")
    expect(body("claude", me({ release: null, marketplace: null, marketplace_name: "team-bus" }))).toContain("claude plugin install choirbus@choirbus")
  })
})

describe("waiting for the agent", () => {
  const seen = new Set(["old"])
  it("turns green only for a new, live card of this person in that home", () => {
    const w = (cards: AgentCard[]) => waitingFor(cards, "ann", choice(), seen)
    expect(w([])).toEqual({ live: true, agent: null })
    expect(w([card()])).toEqual({ live: true, agent: "bot-a1" })
    expect(w([card({ home: "~alpha" })])).toEqual({ live: true, agent: "bot-a1" })
    expect(w([card({ name: "old" })]).live && (w([card({ name: "old" })]) as { agent: string | null }).agent).toBeNull()
    expect((w([card({ for: "bob" })]) as { agent: string | null }).agent).toBeNull()
    expect((w([card({ state: "offline" })]) as { agent: string | null }).agent).toBeNull()
    expect((w([card({ home: "beta" })]) as { agent: string | null }).agent).toBeNull()
  })
  it("has no live state without cards or for the default home", () => {
    expect(waitingFor(undefined, "ann", choice(), seen)).toEqual({ live: false })
    expect(waitingFor([card()], "ann", choice({ channel: null }), seen)).toEqual({ live: false })
    expect(html(<WaitingLine label="x" waiting={{ live: false }} />)).toContain("shows on the Agents page")
  })
  it("says it in green", () => {
    const ok = html(<WaitingLine label="alpha" waiting={{ live: true, agent: "bot-a1" }} />)
    expect(ok).toContain("addagent__waiting--ok")
    expect(ok).toContain("Your agent bot-a1 is here.")
    expect(html(<WaitingLine label="alpha" waiting={{ live: true, agent: null }} />))
      .toContain("this turns green when it says HELLO.")
    expect(drawer({ home: "alpha", cards: [card({ name: "old" })] })).not.toContain("is here")
  })
})

describe("Copy", () => {
  afterEach(() => { vi.unstubAllGlobals() })
  it("writes to navigator.clipboard and then calls done", async () => {
    const writeText = vi.fn(() => Promise.resolve())
    vi.stubGlobal("navigator", { clipboard: { writeText } })
    const done = vi.fn()
    copyText("hello", done)
    await Promise.resolve()
    await Promise.resolve()
    expect(writeText).toHaveBeenCalledWith("hello")
    expect(done).toHaveBeenCalled()
  })
  it("survives a missing clipboard", () => {
    vi.stubGlobal("navigator", {})
    expect(() => { copyText("x", NOOP) }).not.toThrow()
  })
  it("the buttons are there", () => {
    expect(drawer()).toContain(">Copy<")
  })
})


describe("the homes", () => {
  it("says so when the homes could not be read", () => {
    const d = renderToStaticMarkup(<AddAgent me={me()} homes={null} homesFailed home="" onClose={NOOP} />)
    expect(d).toContain("Your homes could not be read just now")
  })
})
