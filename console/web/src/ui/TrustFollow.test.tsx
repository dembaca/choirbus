import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import type { Operator } from "../api/types"
import {
  FOLLOW_DEFAULT, FOLLOW_NOTE, followEnded, followProblem, followText, hostsOf, loadFollows, OtherHomes, repoOf, saveFollow, type SavedFollow,
} from "./TrustFollow"

const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [], build: { version: null, commit: null } } as unknown as Operator
const HOME = { name: "projekt-x", owner: "sub-alice", owner_anchor: "alice", state: "active" as const }
const NOW = 1_800_000_000

function storage(): Map<string, string> {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
    removeItem: (k: string) => { kept.delete(k) },
  })
  return kept
}

afterEach(() => { vi.unstubAllGlobals() })

describe("RT-6.54 the Manage page's follow of another person's crown", () => {
  it("starts off, with sandboxed only on and no other condition", () => {
    expect(FOLLOW_DEFAULT).toEqual({ on: false, whose: "owner", sandboxed: true, repo: "", hosts: "" })
  })

  it("says before a gesture why a choice cannot be signed", () => {
    const on = { ...FOLLOW_DEFAULT, on: true }
    expect(followProblem(on, "alice")).toBeNull()
    expect(followProblem({ ...on, whose: "any" }, undefined)).toBeNull()
    expect(followProblem({ ...on, whose: "any", sandboxed: false }, "alice")).toContain("Sandboxed only")
    expect(followProblem(on, undefined)).toContain("anchor is not known")
    // a pattern on the whole remote, no regular expression (the read of #1063): typed case and blanks are folded
    expect(followProblem({ ...on, repo: " GitHub.com/Acme/* " }, "alice")).toBeNull()
    expect(repoOf(" GitHub.com/Acme/* ")).toBe("github.com/acme/*")
    expect(followProblem({ ...on, repo: "github\\.com[:/]acme/" }, "alice")).toContain("repo pattern takes")
    expect(followProblem({ ...on, repo: "a".repeat(257) }, "alice")).toContain("longer than 256")
    expect(followProblem({ ...on, hosts: Array.from({ length: 17 }, (_, i) => `h${i}`).join(",") }, "alice")).toContain("At most 16")
    // the end of a follow has no condition to fail on
    expect(followProblem({ ...FOLLOW_DEFAULT, whose: "any", sandboxed: false, repo: "(" }, undefined)).toBeNull()
  })

  it("reads host names as typed: commas or blanks, lower case, each once", () => {
    expect(hostsOf(" Mac-Studio, nuc  mac-studio,")).toEqual(["mac-studio", "nuc"])
    expect(hostsOf("")).toEqual([])
  })

  it("says what this browser signed, and requests only once it ran out or the home changed its owner", () => {
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 86400, owner: "alice" }
    expect(followText(undefined, "alice", NOW)).toBe("requests only")
    expect(followText({ ...s, on: false }, "alice", NOW)).toBe("requests only")
    expect(followText(s, "alice", NOW)).toBe("followed until 2027-01-16")
    expect(followText(s, "alice", NOW + 86400)).toContain("ran out")
    expect(followText(s, "bob", NOW)).toContain("another owner")
    // "the home's owner, whoever it is" follows the home, not the person
    expect(followText({ ...s, whose: "any" }, "bob", NOW)).toBe("followed until 2027-01-16")
  })

  it("keeps what was signed per anchor and home, and reads nothing of another form", () => {
    const kept = storage()
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 1, owner: "alice" }
    saveFollow("ann", "projekt-x", s)
    saveFollow("ann", "other", { ...s, on: false })
    expect(loadFollows("ann")).toEqual({ "projekt-x": s, other: { ...s, on: false } })
    expect(loadFollows("bob")).toEqual({})
    kept.set("cb.trust.follow.ann", JSON.stringify({ a: { on: "yes" }, b: s }))
    expect(loadFollows("ann")).toEqual({ b: s })
    kept.set("cb.trust.follow.ann", "[")
    expect(loadFollows("ann")).toEqual({})
  })

  it("lists the homes of other people with what was signed here, and says where a follow counts", () => {
    storage()
    saveFollow("ann", "projekt-x", { ...FOLLOW_DEFAULT, on: true, until: Math.floor(Date.now() / 1000) + 86400, owner: "alice" })
    const html = renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-alice": "alice" }}
      member={[HOME, { name: "quiet", owner: "sub-bob", state: "halted" }]} />)
    for (const t of ["Homes of other people", "owner alice", "followed until", "requests only", "Follow settings of projekt-x", "never an approval"]) {
      expect(html).toContain(t)
    }
    expect(html).toContain(FOLLOW_NOTE.slice(0, 40))
    // without a login's anchor the rows are the list only: nothing to sign with
    const plain = renderToStaticMarkup(<OtherHomes api={mockApi()} me={{ ...me, anchor: undefined }} names={{}} member={[HOME]} />)
    expect(plain).not.toContain("<button")
    expect(plain).not.toContain("requests only")
  })

  it("says so when the home got another owner than the one followed, until she follows the new one or leaves it", () => {
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 86400, owner: "alice" }
    expect(followEnded(s, "bob", NOW)).toBe(true)
    expect(followEnded(s, "alice", NOW)).toBe(false)
    expect(followEnded(s, undefined, NOW)).toBe(false)             // an owner without an anchor says nothing
    expect(followEnded({ ...s, on: false }, "bob", NOW)).toBe(false)
    expect(followEnded({ ...s, whose: "any" }, "bob", NOW)).toBe(false)   // follows the home, not the person
    expect(followEnded(s, "bob", NOW + 86400)).toBe(false)          // run out: nothing ended by the owner
    expect(followEnded({ ...s, left: "bob" }, "bob", NOW)).toBe(false)
    expect(followEnded({ ...s, left: "bob" }, "carol", NOW)).toBe(true)  // the next owner is a new notice
    expect(followEnded(undefined, "bob", NOW)).toBe(false)

    storage()
    saveFollow("ann", "projekt-x", { ...s, until: Math.floor(Date.now() / 1000) + 86400 })
    const moved = { ...HOME, owner: "sub-bob", owner_anchor: "bob" }
    const html = renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-bob": "bob" }} member={[moved]} />)
    for (const t of ["no longer follow its crown", "Also follow bob", "Leave it", "another owner than the one you follow"]) {
      expect(html).toContain(t)
    }
    saveFollow("ann", "projekt-x", { ...s, until: Math.floor(Date.now() / 1000) + 86400, left: "bob" })
    const left = renderToStaticMarkup(<OtherHomes api={mockApi()} me={me} names={{ "sub-bob": "bob" }} member={[moved]} />)
    expect(left).not.toContain("Also follow bob")
    expect(left).toContain("another owner than the one you follow")   // the row still says why it is requests only
  })
})
