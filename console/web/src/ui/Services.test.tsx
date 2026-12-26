import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import type { ServiceTile } from "../api/types"
import { ServiceMark, Services, sentence, stamp } from "./Services"
import { Stats } from "./Stats"

const tile = (over: Partial<ServiceTile>): ServiceTile =>
  ({ id: "bridge", state: "ok", since: null, last: null, reason: null, numbers: {}, ...over })
const at = Math.floor(new Date(2026, 11, 14, 7, 30).getTime() / 1000)
const shown = (t: ServiceTile) => renderToStaticMarkup(<Services tiles={[t]} />)

describe("the service tiles (ADR-044)", () => {
  it("shows an OK tile with its time and numbers, and no sentence", () => {
    const html = shown(tile({ since: at, numbers: { oldest_undelivered_sec: 0, homes_stuck: 2 } }))
    expect(html).toContain('aria-label="Bridge: OK, since 14 Dec, 07:30"')
    expect(html).toContain("<dd>none</dd>")
    expect(html).toContain("<dd>2</dd>")
    expect(html).not.toContain("service__why")
  })

  it("says why a tile is at fault", () => {
    const html = shown(tile({ state: "fault", reason: "mattermost", numbers: { oldest_undelivered_sec: 1740, homes_stuck: null } }))
    expect(html).toContain('aria-label="Bridge: Fault"')
    expect(html).toContain("<dd>29 min</dd>")
    expect(html).toContain("<dd>n/a</dd>")
    expect(html).toContain("lost its connection to Mattermost")
  })

  it("never shows a reason word it does not know", () => {
    for (const reason of ["<b>x</b>", "toString", "__proto__", null]) {
      expect(sentence(tile({ state: "fault", reason }))).toBe("The bridge reports a fault.")
    }
  })

  it("tells a silent service from one that never wrote", () => {
    expect(sentence(tile({ id: "auth", state: "none", last: at }))).toBe("The login service stopped writing reports, so its state is not known.")
    expect(sentence(tile({ id: "auth", state: "none" }))).toBe("The login service has sent no report, so its state is not known.")
    expect(shown(tile({ id: "auth", state: "none", last: at }))).toContain('aria-label="Login service: No report, last report 14 Dec, 07:30"')
  })

  it("writes today's time alone", () => {
    expect(stamp(at, new Date(2026, 11, 14, 23, 0))).toBe("07:30")
    expect(stamp(at, new Date(2026, 11, 15, 0, 1))).toBe("14 Dec, 07:30")
  })

  it("marks the tab for a fault before a missing report, and not at all when all is well", () => {
    const mark = (...tiles: ServiceTile[]) => renderToStaticMarkup(<ServiceMark answer={{ services: tiles, grafana: null }} />)
    expect(mark(tile({ state: "none" }), tile({ state: "fault" }))).toContain('aria-label="a service has a fault"')
    expect(mark(tile({}), tile({ state: "none" }))).toContain('aria-label="a service sends no report"')
    expect(mark(tile({}))).toBe("")
    expect(renderToStaticMarkup(<ServiceMark answer={null} />)).toBe("")
  })
})

describe("the Stats page (ADR-044)", () => {
  const page = async (grafana: string | null) => {
    const api = mockApi()
    const services = { ...(await api.services()), grafana }
    return renderToStaticMarkup(<Stats api={api} onFail={() => {}} range="24h" onRange={() => {}} services={services} unread />)
  }

  it("shows the four tiles and the link to Grafana, also while nothing was read for the cards", async () => {
    const html = await page("https://grafana.example.org/d/choirbus")
    expect(html.match(/<article/g)).toHaveLength(4)
    expect(html).toContain('href="https://grafana.example.org/d/choirbus"')
  })

  it("has no link without an address", async () => {
    expect(await page(null)).not.toContain("Open in Grafana")
  })
})
