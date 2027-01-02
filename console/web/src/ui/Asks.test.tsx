import { describe, expect, it, vi } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import { mockApi } from "../api/mock"
import type { Ask } from "../api/types"
import { CLASS_WAIT_MS } from "./askMemory"
import { ANSWER_START, answeredText, answersOf, answerStep, AnswerView, askFoldKey, askGroup, askGroupFolded, askKey, Asks, expiredOpen, inState, shownAsks,
  canAnswer, choiceOf, refusedText, unsignedMark, UNSIGNED_NOTE, groupAsks, holdKeyRepeat, NewBadge, REFUSED, sendAnswer, toggled, Unfolded, WaivedNote, whyNotHere } from "./Asks"
import { DEFAULT_PREFS } from "../prefs"
import { AnswerRefused, type ConsoleApi } from "../api/types"
import { SignedOutError } from "../api/http"
import css from "./Asks.css?raw"
import { AskSigns } from "./AskSign"
import { Decision, decisionParts, languageOf } from "./Decision"
import type { ReactElement } from "react"
import { gaps } from "./gaps"
import { sourceText } from "../sourceText"
import { shellTokens } from "./shell"
import { PostRow } from "./Detail"
import { ANSWER_DISABLED, ANSWER_IN_MATTERMOST, answerDisabled, overNats, ThreadDrawer } from "./ThreadDrawer"

const base: Ask = {
  id: "a1", by: "agent-x", displayName: "x", home: "dev", kind: "approval", human: "dion",
  need: "Ship it?", at: Date.now() - 60_000, end: "open", forMe: true, mayAnswer: true,
  agentGone: false, threadId: "a1", answers: [], chosen: null,
}

describe("Asks (#285)", () => {
  it("lists a row with chip, need, meta and a thread button, folded", () => {
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[base]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html).toContain("for you")
    expect(html).toContain("Ship it?")
    expect(html).toContain('aria-expanded="false"')
    expect(html).toContain("Thread, n/a posts, 0 new")
    expect(html).not.toContain("Chat with agent")
  })

  it("says \"for you\" only while the ask waits on you (#311)", () => {
    const page = (ask: Ask) => renderToStaticMarkup(
      <Asks api={mockApi()} asks={[ask]} onThread={() => {}} onOpenThread={() => {}} prefs={{ ...DEFAULT_PREFS, asksState: "all" }} />)
    expect(page(base)).toContain("for you")
    const answered = { ...base, end: "answered" as const, chosen: "go", answers: ["go", "no-go"] }
    expect(page(answered)).toContain(answeredText(answered))   // the state says what came of it
    expect(page(answered)).not.toContain("for you")            // and nobody is asked any more
    expect(page({ ...base, end: "expired" as const })).not.toContain("for you")
  })

  it("draws the red count only for new posts", () => {
    expect(renderToStaticMarkup(<NewBadge n={0} />)).toBe("")
    expect(renderToStaticMarkup(<NewBadge n={3} />)).toContain(">3<")
  })

  it("disables the reply field and says why", () => {
    const html = renderToStaticMarkup(
      <ThreadDrawer api={mockApi()} ask={base} onClose={() => {}} onRead={() => {}} onFail={() => {}} />)
    expect(html).toContain("<textarea disabled")
    expect(html).toContain(ANSWER_DISABLED)
    expect(html).toContain("<button type=\"submit\" disabled")
  })

  it("shows no reply field for a thread a post id opened: it belongs to no ask (#1624, #796 review)", () => {
    const html = renderToStaticMarkup(
      <ThreadDrawer api={mockApi()} postId="n1:dev:3" onClose={() => {}} onRead={() => {}} onFail={() => {}} />)
    expect(html).not.toContain("<textarea")
    expect(html).not.toContain('aria-label="Reply"')
    expect(html).toContain("Thread")            // the thread view stands, read only
    const withAsk = renderToStaticMarkup(
      <ThreadDrawer api={mockApi()} ask={base} onClose={() => {}} onRead={() => {}} onFail={() => {}} />)
    expect(withAsk).toContain('aria-label="Reply"')
  })

  const unfolded = (ask: Ask) =>
    renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)
  const three = ["Ship it", "Hold until Monday", "Ask the owner"]

  it("answer 1: shows exactly the ask's own answers in order; an approval with none reads go / no-go", () => {
    expect(answersOf({ ...base, answers: ["Yes, merge", "Not now"] })).toEqual(["Yes, merge", "Not now"])
    expect(answersOf(base)).toEqual(["go", "no-go"])
    expect(answersOf({ ...base, kind: "question" })).toEqual([])  // never invented
    const html = unfolded({ ...base, kind: "question" })
    expect(html).not.toContain("<button type=\"button\" disabled")
    const ordered = unfolded({ ...base, answers: three })
    expect(ordered.indexOf("Ship it")).toBeLessThan(ordered.indexOf("Hold until Monday"))
    expect(ordered.indexOf("Hold until Monday")).toBeLessThan(ordered.indexOf("Ask the owner"))
  })

  it("answer 2: more than two answers get key caps A to D, exactly two stand side by side without letters", () => {
    const stack = unfolded({ ...base, answers: [...three, "Fourth way"] })
    expect(stack).toContain("asks__answers--stack")
    for (const key of ["A", "B", "C", "D"]) expect(stack).toContain(`>${key}</kbd>`)
    expect(stack).toContain("Fourth way")
    const side = unfolded({ ...base, answers: ["Yes", "No"] })
    expect(side).toContain("asks__answers--side")
    expect(side).not.toContain("<kbd")
    expect(unfolded(base)).not.toContain("<kbd")
  })

  const card = {
    context: "Two PRs touch the same file.\nMine is smaller.", recommendation: "Merge mine first.",
    where: "PR 118", decision: "Merge PR 118 into main",
  }

  it("answer 3: the card's Context, Recommendation and Where, each caption above its text; an empty one left out", () => {
    const html = unfolded({ ...base, ...card })
    const at = (s: string) => html.indexOf(s)
    expect(at(">Context<")).toBeLessThan(at("Two PRs touch the same file."))
    expect(at("Two PRs touch the same file.")).toBeLessThan(at(">Recommendation<"))
    expect(at(">Recommendation<")).toBeLessThan(at("Merge mine first."))
    expect(at("Merge mine first.")).toBeLessThan(at(">Where<"))
    expect(at(">Where<")).toBeLessThan(at("PR 118<"))
    expect(html).toContain("Two PRs touch the same file.<br/>Mine is smaller.")  // line breaks kept (#519)
    const some = unfolded({ ...base, ...card, recommendation: "", where: "  " })
    expect(some).toContain(">Context<")
    for (const caption of [">Recommendation<", ">Where<"]) expect(some).not.toContain(caption)
    for (const caption of [">Context<", ">Recommendation<", ">Where<"]) expect(unfolded(base)).not.toContain(caption)
  })

  it("\"Chat with agent\" comes last, below the card at its left edge (dembaca, 2026-12-07)", () => {
    const html = unfolded({ ...base, context: "Some context" })
    expect(html.indexOf("Chat with agent")).toBeGreaterThan(html.indexOf('aria-label="Answer"'))
    expect(html.indexOf("Chat with agent")).toBeGreaterThan(html.indexOf("Some context"))
    expect(css).toMatch(/\.asks__unfolded \{[^}]*flex-direction: column;[^}]*align-items: flex-start/)
  })

  it("answer 3: long text wraps at about 78 characters, never cut, never scrolled inside", () => {
    expect(css).toMatch(/\.asks__unfolded-main \{[^}]*max-width: 78ch;[^}]*overflow-wrap: anywhere/)
    expect(css).toMatch(/\.asks__text \{ white-space: pre-wrap; \}/)
    expect(css).not.toMatch(/text-overflow|line-clamp|overflow(-y)?: (auto|scroll|hidden)/)
    const long = "x ".repeat(600).trim()
    expect(unfolded({ ...base, context: long })).toContain(long)
  })

  it("the answer box counts as approval of the decision's wording, never of the title", () => {
    const html = unfolded({ ...base, ...card })
    expect(html).toMatch(/This counts as your approval of:<\/p><div class="asks__text asks__decision">Merge PR 118 into main<\/div>/)
    expect(html).not.toMatch(/asks__decision">Ship it\?/)
    const none = unfolded(base)
    expect(none).not.toContain("This counts as your approval of:")
    expect(none).toContain("states no decision of its own")
  })

  it("the answer box hands the decision the ask's refs: the id stays word for word and is itself the link (#796 review)", () => {
    const refs = {
      posts: new Map([["n1:dev:3", { id: "n1:dev:3", rootId: null, author: "hu:robin", at: 1765000800000 }]]),
      locked: new Set<string>(["x"]), cards: [], onOpen: () => {},
    }
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...base, ...card, decision: "Approve n1:dev:3 now" }}
      fresh={0} onOpenThread={() => {}} onThread={() => {}} refs={refs} />)
    expect(html).toMatch(/class="md__post"[^>]*title="hu:robin, [^"]* · n1:dev:3"[^>]*>n1:dev:3</)   // the id is its own link, the tooltip says a person (jhaq #796 review)
    expect(html).not.toMatch(/>robin/)             // the name and time never replace the id (ADR-015), only the tooltip names them
    expect(html).toContain("Approve")             // and the wording around it stays as written
    const locked = renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...base, ...card, decision: "Delete n1:x:12, keep n1:x:13" }}
      fresh={0} onOpenThread={() => {}} onThread={() => {}} refs={refs} />)
    expect(locked).toContain("n1:x:12")            // a locked home keeps the id, both stay apart
    expect(locked).toContain("n1:x:13")
    expect(locked).not.toContain("~x<")            // no home stands in the id's place
  })

  it("the card is the ask's Markdown, inert: HTML stays text (#519)", () => {
    const html = unfolded({ ...base, context: "<img src=x onerror=alert(1)> **bold**" })
    expect(html).not.toContain("<img")
    expect(html).toContain("&lt;img src=x onerror=alert(1)&gt; <strong>bold</strong>")
  })

  it("renders the card's list, bold, inline code and https link; HTML and javascript: stay inert (#519)", () => {
    const html = unfolded({
      ...base,
      context: "Two options:\n\n- **merge** `PR 118` first\n- read [the PR](https://github.com/o/r/pull/118)",
      recommendation: "<script>alert(1)</script> and [click](javascript:alert(1))",
      decision: "Merge <b>PR 118</b>",
    })
    expect(html).toContain("<ul><li><p><strong>merge</strong> <code>PR 118</code> first</p></li>")
    expect(html).toContain('<a href="https://github.com/o/r/pull/118" title="https://github.com/o/r/pull/118" ' +
      'rel="noopener noreferrer" target="_blank" class="md__label">the PR</a>' +
      '<span class="md__target"> (<span class="md__url">https://github.com/o/r/pull/118</span>)</span>')
    expect(html).not.toContain("<script")
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt; and [click](javascript:alert(1))")
    expect(html).not.toContain('href="javascript:')
    expect(html).toContain("Merge &lt;b&gt;PR 118&lt;/b&gt;")
  })

  it("shows the decision an approval counts for as plain text, exactly as written (#519)", () => {
    const decision = "Merge **PR 118** [into](https://a.example) main\n  - then `tag`\n```x\ny\n```"
    const html = unfolded({ ...base, decision })
    const box = html.slice(html.indexOf("This counts as your approval of:"))
    // the one code span loses its two backticks (#1899); the fence's three stay the fence's
    expect(textOf(decisionBox(html))).toBe(decision.replace("`tag`", "tag"))
    expect(rawOf(html)).toBe(decision)
    expect(box).not.toMatch(/<strong>PR|<a |<pre>|<li>/)
  })

  /** The decision's element with all it holds, to its own closing tag. */
  const decisionBox = (html: string): string => {
    const from = html.indexOf('<div class="asks__text asks__decision">')
    let depth = 0
    for (const tag of html.slice(from).matchAll(/<(\/?)div\b[^>]*>/g)) {
      depth += tag[1] ? -1 : 1
      if (depth === 0) return html.slice(from, from + tag.index + tag[0].length)
    }
    throw new Error("no decision")
  }
  /** What the browser reads as the element's text: the tags gone, the entities back. */
  const textOf = (html: string): string => html.replace(/<[^>]*>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&amp;/g, "&")
  const boxes = (html: string): string[] =>
    [...decisionBox(html).matchAll(/<div class="asks__cmd">(.*?)<\/div>/gs)].map((m) => textOf(m[1]))
  const rawOf = (html: string): string | null => {
    const m = html.match(/<div class="asks__text asks__rawtext">(.*?)<\/div>/s)
    return m ? textOf(m[1]) : null
  }
  const whole = (decision: string): string =>
    decisionParts(decision).map((p) => typeof p === "string" ? p : p.open + p.body + p.close).join("")

  // [case, the decision, what each box holds, what the normal view reads as; null: the decision itself]
  it.each<[string, string, string[], string | null]>([
    ["no command", "Merge PR 118 into main\nand tag it", [], null],
    ["one command", "Run this:\n```sh\nmake  release \n```", ["make  release \n"], "Run this:\nshmake  release \n"],
    ["several commands", "First\n```\na\n```\nthen\n\n~~~\nb\n~~~\n\ndone", ["a\n", "b\n"], "First\na\nthen\n\nb\n\ndone"],
    ["an unclosed fence", "Run:\n```bash\nrm x # y\n\n~~~\nz\n~~~\nnot closed", ["```bash\nrm x # y\n\n~~~\nz\n~~~\nnot closed"], null],
    ["an empty block", "```\n```", [""], ""],
    ["markdown and backticks inside", "~~~\necho `date` **x** [a](https://a.example) \\| # h\n```\n~~~",
      ["echo `date` **x** [a](https://a.example) \\| # h\n```\n"], "echo `date` **x** [a](https://a.example) \\| # h\n```\n"],
    ["a longer fence around a shorter one", "````\n```\n````", ["```\n"], "```\n"],
    ["words after the language", "```bash approved by the owner\nls\n```", ["ls\n"], null],
    ["one word that is no language", "```APPROVED\nls\n```", ["ls\n"], null],
    ["a hidden character in the fence line", "```sh\u200b\nls\n```", ["ls\n"], null],
    ["HTML inside and outside", "</div><script>x</script> &amp;\n```\n</div><img src=x onerror=alert(1)> &lt;\n```",
      ["</div><img src=x onerror=alert(1)> &lt;\n"], "</div><script>x</script> &amp;\n</div><img src=x onerror=alert(1)> &lt;\n"],
    ["look-alikes, direction and invisible characters", "p\u0430ypal \u202eevil\n```bash\ncurl \u200bx\u00a0y \u2066z\r\n# \u202e\n```",
      ["curl \u200bx\u00a0y \u2066z\r\n# \u202e\n"], "p\u0430ypal \u202eevil\nbashcurl \u200bx\u00a0y \u2066z\r\n# \u202e\n"],
  ])("the decision with %s: the box holds the block's body, Raw what is signed (#1691)", (_, decision, commands, seen) => {
    const html = unfolded({ ...base, decision })
    expect(boxes(html)).toEqual(commands)
    expect(textOf(decisionBox(html))).toBe(seen ?? decision)
    expect(rawOf(html)).toBe(textOf(decisionBox(html)) === decision ? null : decision)
    expect(whole(decision)).toBe(decision)
    expect(decisionBox(html)).not.toMatch(/<(?!\/?(div|span)[\s>])/)
  })

  const spans = (html: string): string[] =>
    [...decisionBox(html).matchAll(/<code>(.*?)<\/code>/gs)].map((m) => textOf(m[1]))

  // [case, the decision, what each code span holds, what the normal view reads as]
  it.each<[string, string, string[], string]>([
    ["one pair", "Run `make release` now", ["make release"], "Run make release now"],
    ["several pairs on several lines", "`a` and `b`\nthen `c`", ["a", "b", "c"], "a and b\nthen c"],
    ["markdown inside", "`**x** [a](https://a.example)`", ["**x** [a](https://a.example)"], "**x** [a](https://a.example)"],
    ["a lone backtick after a pair", "`a` and ` b", ["a"], "a and ` b"],
    ["a double run within a pair", "`a``b`", ["a``b"], "a``b"],
    ["a pair before a fenced block", "Set `x`:\n\n```\n`y`\n```", ["x"], "Set x:\n\n`y`\n"],
  ])("the decision with %s: drawn as code, Raw exactly the decision (#1899)", (_, decision, inside, seen) => {
    const html = unfolded({ ...base, decision })
    expect(spans(html)).toEqual(inside)
    expect(textOf(decisionBox(html))).toBe(seen)
    expect(rawOf(html)).toBe(decision)
  })

  it.each<[string, string]>([
    ["a backtick without a partner", "don`t merge"],
    ["two backticks in a row", "``a``"],
    ["three backticks within a line", "say ```a``` now"],
    ["an empty pair", "a `` b"],
    ["a pair of white space only", "a ` \t\u00a0\u3000` b"],
    ["a pair across a line break", "a `b\nc` d"],
    ["a pair across a line separator", "a `b\u2028c` d"],
    ["a fence line that stays as written", "~~~ `a` approved\nls\n~~~"],
    ["a fence never closed", "```\nrm `x`"],
    ["look-alike backticks", "\uff40a\uff40 \u02cbb\u02cb"],
  ])("the decision with %s stays as written (#1899)", (_, decision) => {
    const html = unfolded({ ...base, decision })
    expect(spans(html)).toEqual([])
    // every backtick is still there; only a tidied fence's own lines leave the view
    expect(textOf(decisionBox(html)).split("`").length).toBe(decision.split("`").length)
  })

  it("no two siblings share a key where a stretch begins with a span (#1899)", () => {
    // the server renderer says nothing about a repeated key, so the tree is read
    type El = ReactElement<{ children?: unknown; text?: string }>
    const all = (node: unknown): El[] => Array.isArray(node) ? node.flatMap(all)
      : node !== null && typeof node === "object" && "props" in node ? [node as El, ...all((node as El).props.children)] : []
    const plain = all(Decision({ text: "`git push` to main `now`" })).find((el) => typeof el.props.text === "string")!
    const drawn = (plain.type as (props: unknown) => El)(plain.props)
    const keys = (drawn.props.children as unknown[]).flat().flatMap((el) => (el as El | "")  ? [(el as El).key] : [])
    expect(keys.length).toBeGreaterThan(3)
    expect(new Set(keys).size).toBe(keys.length)
  })

  it("keeps hidden, look-alike and long white space marked inside a code span, and counted (#1899)", () => {
    const decision = "Run `p\u0430y\u200b \u202e" + " ".repeat(12) + "x` now"
    const html = unfolded({ ...base, decision })
    const span = decisionBox(html).match(/<code>(.*)<\/code>/s)![1]
    expect(span).toContain('<span class="drawn__kept" data-cp="200B"><span class="asks__ch">\u200b</span></span>')
    expect(span).toContain('data-cp="202E"')
    expect(span).toContain('<span class="drawn__far" title="U+0430">\u0430</span>')
    expect(span).toContain('data-gap="12 spaces"')
    expect(textOf(span)).toBe(decision.slice(5, decision.lastIndexOf("`")))
    expect(html.replaceAll("<!-- -->", "")).toContain("1 character from another character set")
    expect(rawOf(html)).toBe(decision)
  })

  it("a backtick beside a hidden character still delimits, and the character stays marked (#1899)", () => {
    const decision = "a `\u200b` b `\u0301x`"
    const html = unfolded({ ...base, decision })
    expect(spans(html)).toEqual(["\u200b", "\u0301x"])
    expect(decisionBox(html)).toContain('data-cp="200B"')
    expect(decisionBox(html)).toContain('data-cp="0301"')
    expect(rawOf(html)).toBe(decision)
  })

  it("counts white space after a post id within a line as before a line's middle, not its start (#1899)", () => {
    const refs = { posts: new Map(), locked: new Set<string>(), cards: [], onOpen: () => {} }
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...base, ...card,
      decision: "n1:dev:3" + " ".repeat(12) + "x" }} fresh={0} onOpenThread={() => {}} onThread={() => {}} refs={refs} />)
    expect(html).toContain('data-gap="12 spaces"')
  })

  it("keeps a post id in backticks word for word, and as its link (#1899, #796)", () => {
    const refs = {
      posts: new Map([["n1:dev:3", { id: "n1:dev:3", rootId: null, author: "hu:robin", at: 1765000800000 }]]),
      locked: new Set<string>(["x"]), cards: [], onOpen: () => {},
    }
    const decision = "Delete `n1:dev:3`, keep `n1:x:13` and `post n1:dev:4`"
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...base, ...card, decision }}
      fresh={0} onOpenThread={() => {}} onThread={() => {}} refs={refs} />)
    expect(html).toMatch(/<code><button[^>]*class="md__post"[^>]*>n1:dev:3<\/button><\/code>/)
    expect(html).toMatch(/<code><span class="md__post md__post--locked".*?n1:x:13<\/span><\/code>/)
    // the lock stands with its space before the id it keeps
    expect(textOf(decisionBox(html)).replace("  ", " ")).toBe(decision.replaceAll("`", ""))
    expect(rawOf(html)).toBe(decision)
  })

  it("marks hidden and look-alike characters without changing them (#1691)", () => {
    const html = unfolded({ ...base, decision: "```bash\ncurl p\u0430y\u200b.example \u202e # Grüße\n```" })
    const box = decisionBox(html)
    expect(box).toContain('<span class="drawn__kept" data-cp="200B"><span class="asks__ch">\u200b</span></span>')
    expect(box).toContain('data-cp="202E"')
    expect(box).toContain('<span class="drawn__far" title="U+0430">\u0430</span>')
    expect(box).not.toContain('title="U+00FC"')
    expect(html.replaceAll("<!-- -->", "")).toContain("1 character from another character set")
    expect(css).toMatch(/\.asks__cmd \{[^}]*unicode-bidi: isolate-override/)
    expect(css).toMatch(/\.asks__ch \{[^}]*display: inline-block; font-size: 0/)
  })

  it.each<[string, string, string[]]>([
    ["spaces within a line", `ls${" ".repeat(9)}x`, ["9 spaces"]],
    ["as many as pass", `ls${" ".repeat(8)}x\n${" ".repeat(32)}y\n\tz\tq\n\n\nend`, []],
    ["deep indentation", `${" ".repeat(33)}rm -rf .`, ["33 spaces"]],
    ["tabs", "ok\t\trm\n\t\t\t\t\tx", ["2 tabs", "5 tabs"]],
    ["trailing spaces and tabs", `a${" ".repeat(5)}\t\nb`, ["6 spaces and tabs"]],
    ["blank lines, with spaces on them", "a\n\n  \n\t\nrm x", ["3 blank lines"]],
    ["blank lines before all", "\n\n\n\nx", ["4 blank lines"]],
  ])("names long white space in a box: %s (#1692)", (_, body, labels) => {
    expect(gaps(`${body}\n`).map((g) => g.label)).toEqual(labels)
    for (const language of ["bash", ""]) {
      const decision = `\`\`\`${language}\n${body}\n\`\`\``
      const box = decisionBox(unfolded({ ...base, decision }))
      expect([...box.matchAll(/data-gap="([^"]*)"/g)].map((m) => m[1])).toEqual(labels)
      expect(boxes(unfolded({ ...base, decision }))).toEqual([`${body}\n`])  // no character lost
    }
  })

  it("wraps a box's lines and draws long white space at no size (#1692)", () => {
    expect(css).toMatch(/\.asks__text \{ white-space: pre-wrap; \}/)  // the box inherits it
    expect(css).not.toMatch(/\.asks__cmd \{[^}]*overflow(-x)?: (auto|scroll)/)
    const [gapsCss, mdCss] = [sourceText("ui/gaps.css"), sourceText("ui/markdown.css")]
    expect(gapsCss).toMatch(/\.asks__gap > \.asks__ch \{[^}]*font-size: 0/)
    expect(gapsCss).toMatch(/\.asks__gap--lines > \.asks__ch \{[^}]*line-height: 0/)
    // and the Markdown's code blocks, in the context and recommendation
    expect(mdCss).toMatch(/\.md pre \{[^}]*white-space: pre-wrap;\s*overflow-wrap: anywhere;/)
    expect(mdCss).not.toMatch(/\.md pre \{[^}]*overflow(-x)?: (auto|scroll)/)
  })

  it.each(["context", "recommendation"] as const)("names long white space in a code block of the %s (#1692)", (key) => {
    const flood = `ok\n\`\`\`a${" ".repeat(40)}b\n${"\n".repeat(200)}x${" ".repeat(500)}y${"\n\u00a0".repeat(9)}\nz`
    const html = unfolded({ ...base, [key]: flood, decision: "rm -rf build" })
    expect([...html.matchAll(/data-gap="([^"]*)"/g)].map((m) => m[1]))
      .toEqual(["40 spaces", "200 blank lines", "500 spaces", "9 blank lines"])
    // outside the characters held at no size there is no long run left
    expect(html.replace(/<span class="asks__ch">[^<]*<\/span>/g, "")).not.toMatch(/ {9}|\n\n\n|\u00a0\n/)
    expect(textOf(decisionBox(html))).toBe("rm -rf build")
  })

  it.each(["\u2800", "\u3164", "\u115f", "\u1160", "\uffa0", "\u034f"])(
    "names a run of the unseen %j in every part of the card (#1692)", (ch) => {
      const flood = `a${ch.repeat(300)}b\n\n${`${ch}\n`.repeat(50)}\nc`
      const html = unfolded({ ...base, context: flood, recommendation: flood, where: `w${ch.repeat(100)}` })
      const labels = [...html.matchAll(/data-gap="([^"]*)"/g)].map((m) => m[1])
      expect(labels.filter((l) => l === "300 spaces")).toHaveLength(2)
      expect(labels).toContain("100 spaces")
      expect(html.replace(/<span class="asks__ch">[^<]*<\/span>/g, "")).not.toContain(ch.repeat(9))
    })

  it.each(["\u2800", "\u3164", "\u115f", "\u1160", "\uffa0"])(
    "counts 900 lines each holding one %j as blank lines, in every code block (#1692)", (ch) => {
      const block = `\`\`\`\nx\n${`${ch}\n`.repeat(900)}y\n\`\`\``
      for (const over of [{ context: block }, { recommendation: block }, { decision: block }]) {
        const html = unfolded({ ...base, ...over })
        expect([...html.matchAll(/data-gap="([^"]*)"/g)].map((m) => m[1])).toContain("900 blank lines")
      }
    })

  it("names a run of empty Braille patterns in a decision outside a box, Raw included (#1692)", () => {
    const decision = `go${"\u2800".repeat(300)}now\n\`\`\`sh\nls\n\`\`\``
    const html = unfolded({ ...base, decision })
    expect([...html.matchAll(/data-gap="([^"]*)"/g)].map((m) => m[1])).toEqual(["300 spaces", "300 spaces"])
    expect(rawOf(html)).toBe(decision)
  })

  it("names long white space in a fence line that stays as written (#1692)", () => {
    const decision = `\`\`\`run${" ".repeat(90)}this\nls\n\`\`\``
    const box = decisionBox(unfolded({ ...base, decision }))
    expect(box).toContain('data-gap="90 spaces"')
    expect(textOf(box)).toBe(`\`\`\`run${" ".repeat(90)}this\nls\n\`\`\``)
  })

  it("names only a language it knows above the box (#1691)", () => {
    expect([languageOf("```sh\n"), languageOf("~~~ bash \n"), languageOf("```\n")]).toEqual(["sh", "bash", ""])
    for (const open of ["```approved\n", "```bash x\n", "```sh\u00a0\n", "```Sh\n"]) expect(languageOf(open)).toBeNull()
  })

  const comments = (src: string): string[] => shellTokens(src).filter((t) => t.kind === "comment").map((t) => t.text)

  it.each<[string, string]>([
    ["inside a word", "echo a#b; rm x"],
    ["inside quotes", "echo 'a # b' \"c # d\""],
    ["after an escaped quote", "echo \"a \\\" # b\""],
    ["inside quotes over lines", "echo 'a\n# b'"],
    ["after an escaped space", "echo a\\ #b"],
    ["after a no-break space", "echo a\u00a0#b"],
    ["in a heredoc", "cat <<EOF\n# rm x\nEOF"],
    ["in an indented heredoc", "cat <<-'E'\n\t# $(rm x)\nE"],
    ["after a backslash-newline", "echo a\\\n#b"],
    ["in $'...'", "echo $'\\' # not; rm x'"],
    ["a length", "echo ${#x} ${x#y} $#"],
    ["a base", "echo $((16#ff)) $[16#ff] (( 2#1 ))"],
    ["a substitution in quotes", "echo \"$(echo \" # \")\""],
    ["backticks", "echo `echo a` \"`x \" # `\""],
    ["a quote never closed", "echo \"a\n # b"],
    ["after a single quote never closed", "echo 'a\n# rm x"],
    ["right after a backslash", "echo \\# x"],
    ["in ${x#y}", "echo ${x#y} && echo ${x##*/}"],
    ["comments turned off", "shopt -u interactive_comments\necho # $x"],
  ])("colours no comment %s (#1691)", (_, src) => {
    expect(comments(src)).toEqual([])
    expect(shellTokens(src).map((t) => t.text).join("")).toBe(src)
  })

  it("colours comments, strings, variables and commands where they are plain (#1691)", () => {
    const src = "# first\nA=1 deploy --to \"$ENV # x\" $HOME # it's last\nls | wc -l 2>&1;# x"
    expect(comments(src)).toEqual(["# first", "# it's last"])
    const of = (kind: string) => shellTokens(src).filter((t) => t.kind === kind).map((t) => t.text)
    expect(of("string")).toEqual(['"$ENV # x"'])
    expect(of("var")).toEqual(["$HOME"])
    expect(of("command")).toEqual(["ls", "wc"])
  })

  it("loses no character of any command (#1691)", () => {
    const alphabet = ["a", " ", "\n", "#", "'", '"', "\\", "$", "{", "}", "(", "<", ">", "&", "|", ";", "=", "~", "`", "\u202e", "😀"]
    let seed = 7
    const pick = () => alphabet[(seed = (seed * 48271) % 2147483647) % alphabet.length]
    for (let n = 0; n < 3000; n++) {
      const src = Array.from({ length: n % 30 }, pick).join("")
      expect(shellTokens(src).map((t) => t.text).join("")).toBe(src)
    }
  })

  it("colours bash and sh only (#1691)", () => {
    const of = (lang: string) => decisionBox(unfolded({ ...base, decision: "```" + lang + "\n# x\n```" }))
    expect(of("bash")).toContain("asks__t-comment")
    expect(of("sh")).toContain("asks__t-comment")
    for (const lang of ["", "python", "bash now"]) expect(of(lang)).not.toContain("asks__t-")
    const unclosed = decisionBox(unfolded({ ...base, decision: "```bash\n# x" }))
    expect(unclosed).toContain("asks__cmd")
    expect(unclosed).not.toContain("asks__t-")
  })

  it("boxes a command in the monospaced font, not bold, a long line never cut (#1691)", () => {
    expect(css).toMatch(/\.asks__cmd \{[^}]*font-family: var\(--mono\);[^}]*font-size: 13px;[^}]*line-height: 1\.5;[^}]*font-weight: 400/)
    expect(css).not.toMatch(/\.asks__cmd \{[^}]*white-space/)  // wraps as the decision around it does
    const long = "x".repeat(600)
    expect(boxes(unfolded({ ...base, decision: "```\n" + long + "\n```" }))[0]).toContain(long)
  })

  it("answer 5: the answered state replaces the state in its column", () => {
    expect(answeredText({ ...base, end: "answered", chosen: "go" })).toBe("answered: go")
    expect(answeredText({ ...base, end: "answered", answers: three, chosen: "Hold until Monday" })).toBe("answered: B")
    expect(answeredText({ ...base, end: "answered", answers: ["Yes", "No"], chosen: "No" })).toBe("answered: No")
    expect(answeredText({ ...base, end: "answered", chosen: null })).toBe("answered")  // a reply: no word invented
    const row = renderToStaticMarkup(
      <Asks api={mockApi()} asks={[{ ...base, end: "answered", chosen: "go" }]} onOpenThread={() => {}} onThread={() => {}}
        prefs={{ ...DEFAULT_PREFS, asksState: "answered" }} />)
    expect(row).toContain("answered: go")
    expect(row).not.toContain("chip--open")
  })

  it("answer 6: the narrow window keeps the chip, on a line above the need", () => {
    const narrow = css.slice(css.indexOf("@media (max-width: 799px)"))
    expect(narrow).toMatch(/\.asks__chip \{ grid-column: 1 \/ -1; \}/)
    expect(narrow).not.toMatch(/\.asks__chip[^{]*\{ display: none/)
    expect(narrow).not.toMatch(/\.asks__chip, \.asks__age/)
  })

  it("a reader the API gives the title only sees no caption and an approval's go / no-go as plain text", () => {
    const html = unfolded({ ...base, forMe: false, mayAnswer: false })
    expect(html).not.toContain("asks__box")
    for (const caption of [">Context<", ">Recommendation<", ">Where<"]) expect(html).not.toContain(caption)
    expect(html).toContain("asks__plain")
    expect(html).toContain("no-go")
  })

  it("answer 7: not the operator's to answer, no answer box and the answers as plain text", () => {
    const html = unfolded({ ...base, forMe: false, mayAnswer: false, answers: three })
    expect(html).not.toContain("asks__box")
    expect(html).not.toContain("<button type=\"button\" disabled")
    expect(html).toContain("asks__plain")
    expect(html).toContain("Hold until Monday")
    expect(html).toContain("you read it")
    expect(unfolded(base)).toContain("asks__box")
  })

  it("answer 8: the thread button is a labelled inline svg and the number alone", () => {
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[base]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html).toMatch(/<svg[^>]*role="img"[^>]*aria-label="Thread"/)
    expect(html).not.toContain("posts</")
    expect(html).not.toMatch(/[\u{1F300}-\u{1FAFF}]/u)
  })

  it("keeps every write disabled: buttons and reply field", () => {
    const html = unfolded({ ...base, answers: three })
    expect(html.match(/<button type="button" disabled/g)?.length).toBe(3)
  })

  it("says under the heading only how many asks are open", () => {
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[base]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html.replaceAll("<!-- -->", "")).toContain('<span class="page-head__sub">1 open</span>')
    expect(html).not.toContain("0.111.0")
    expect(html).not.toContain("answering here comes with its own build")
  })
})

describe("an ask over NATS (#380)", () => {
  const nats: Ask = {
    ...base, id: "n1:dev:2105", threadId: "n1:dev:2105", need: "Turn piece 6 on?",
    context: "Asked over NATS.", decision: "Turn piece 6 on for dev", answers: ["go", "no-go"],
  }
  const unfolded = (ask: Ask) =>
    renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)

  it("is a row of the same list, keyed by its NATS post id, marked over NATS", () => {
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[base, nats]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html.match(/class="asks__item"/g)?.length).toBe(2)
    expect(html).toContain("Turn piece 6 on?")
    expect(html.match(/over NATS</g)?.length).toBe(1)  // the Mattermost ask has no mark
    expect(overNats(nats)).toBe(true)
    expect(overNats(base)).toBe(false)
    expect(overNats({ id: "n1:@dm:5" })).toBe(false)  // a direct message is no ask
    expect(overNats({ id: "8xqk3b1zwtrd5mfy6nqpe4hc1o" })).toBe(false)
  })

  it("shows its card and says to answer in Mattermost, every button disabled", () => {
    const html = unfolded(nats)
    expect(html).toContain("Asked over NATS.")
    expect(html).toContain("Turn piece 6 on for dev")
    expect(html).toContain(`Disabled: ${ANSWER_IN_MATTERMOST}.`)
    expect(html).not.toContain(ANSWER_DISABLED)
    expect(html.match(/<button type="button" disabled/g)?.length).toBe(2)
    expect(answerDisabled(base)).toBe(ANSWER_DISABLED)
    const drawer = renderToStaticMarkup(
      <ThreadDrawer api={mockApi()} ask={nats} onClose={() => {}} onRead={() => {}} onFail={() => {}} />)
    expect(drawer).toContain("<textarea disabled")
    expect(drawer).toContain(ANSWER_IN_MATTERMOST)
  })

  it("keeps its title and card plain text, never markup", () => {
    const html = unfolded({ ...nats, need: "<b>x</b>", context: "<img src=x onerror=alert(1)>" })
    expect(html).not.toContain("<img")
    expect(html).toContain("&lt;img src=x onerror=alert(1)&gt;")
    const row = renderToStaticMarkup(
      <Asks api={mockApi()} asks={[{ ...nats, need: "<script>alert(1)</script>" }]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(row).not.toContain("<script>")
    expect(row).toContain("&lt;script&gt;alert(1)&lt;/script&gt;")
  })

  it("two agents listing the same id are two rows, each with its own key and unfolding on its own", () => {
    const mine = { ...base, by: "agent-x" }
    const theirs = { ...base, by: "agent-y", need: "Ship theirs?" }
    const errors = vi.spyOn(console, "error").mockImplementation(() => {})
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[mine, theirs]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(errors).not.toHaveBeenCalled()  // no "two children with the same key"
    errors.mockRestore()
    expect(html.match(/class="asks__item"/g)).toHaveLength(2)
    expect(html).toContain("Ship it?")
    expect(html).toContain("Ship theirs?")
    expect(askKey(mine)).not.toBe(askKey(theirs))
    const one = toggled(new Set(), askKey(mine))
    expect(one.has(askKey(mine))).toBe(true)
    expect(one.has(askKey(theirs))).toBe(false)
    const both = toggled(one, askKey(theirs))
    expect([...both].sort()).toEqual([askKey(mine), askKey(theirs)].sort())
    expect(toggled(both, askKey(mine)).has(askKey(theirs))).toBe(true)  // folding one keeps the other
  })

  it("the mock's ask over NATS may be answered here: its two answers enabled", async () => {
    const nats = (await mockApi().asks()).find((a) => overNats(a))!
    expect(nats.answers).toEqual(["go", "no-go"])
    expect(canAnswer(nats)).toBe(true)
    const html = unfolded(nats)
    expect(html).not.toContain("<button type=\"button\" disabled")
    expect(html.match(/aria-pressed="false"/g)).toHaveLength(2)
    expect(html).not.toContain("Disabled:")
  })

  it("the reader the API gives the title only sees no card of it", () => {
    const { context: _c, decision: _d, ...titleOnly } = nats
    const html = unfolded({ ...titleOnly, forMe: false, mayAnswer: false })
    expect(html).not.toContain("Asked over NATS.")
    expect(html).toContain("This ask is not meant for you")
  })
})

describe("the mock's threads match its asks (#285, owner review)", () => {
  it("every mock ask's thread id has sample posts, the root first", async () => {
    const api = mockApi()
    for (const ask of await api.asks()) {
      const page = await api.thread(ask.threadId)
      expect(page.posts.length, ask.threadId).toBeGreaterThan(0)
      expect(page.posts[0].id).toBe(ask.threadId)
      expect(page.posts[0].rootId).toBeNull()
    }
  })

  it("the drawer's rows for the first mock ask show its posts", async () => {
    const api = mockApi()
    const [first] = await api.asks()
    const page = await api.thread(first.threadId)
    const html = renderToStaticMarkup(<>{page.posts.map((p) => <PostRow key={p.id} post={p} />)}</>)
    expect(html).toContain("documented")
    expect(html).toContain(page.posts[0].author)
  })
})

describe("answering from the console (RT-6.43 step 14)", () => {
  const card = "c".repeat(64)
  const here: Ask = {
    ...base, id: "n1:dev:2105", threadId: "n1:dev:2105", decision: "Turn piece 6 on for dev",
    answers: ["go", "no-go"], cardSha256: card, cut: false, consoleAnswer: true,
  }
  const unfolded = (ask: Ask) =>
    renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)

  it("sends only where the server says so, the card hash in hand, open, the operator's to answer", () => {
    expect(canAnswer(here)).toBe(true)
    for (const not of [
      { ...here, consoleAnswer: false }, { ...here, consoleAnswer: undefined },
      { ...here, cardSha256: undefined }, { ...here, cardSha256: "short" },
      { ...here, end: "answered" as const }, { ...here, end: "expired" as const },
      { ...here, forMe: false, mayAnswer: false }, { ...here, forMe: null, mayAnswer: null },
      { ...here, cut: true }, { ...here, cut: true, full: false },
    ]) expect(canAnswer(not)).toBe(false)
    // a cut record, but the whole wording read from its full card (#667 part 2)
    expect(canAnswer({ ...here, cut: true, full: true })).toBe(true)
    expect(whyNotHere({ ...here, consoleAnswer: false, cut: true, full: true })).not.toContain("whole wording")
  })

  it("an expired approval says it approves nothing and never 'counts as your approval' (#311 point 8)", () => {
    const expired = { ...here, end: "expired" as const }
    const html = unfolded(expired)
    expect(html).not.toContain("This counts as your approval of:")
    expect(html).toContain("It asked for approval of:")
    expect(html).toContain("an answer approves nothing")
    expect(html).not.toMatch(/<button type="button">/)  // no answer button at all
    // the logic is unchanged: an expired ask cannot be answered here, an open one still can
    expect(canAnswer(expired)).toBe(false)
    expect(canAnswer(here)).toBe(true)
    expect(unfolded(here)).toContain("This counts as your approval of:")
  })

  it("says where to answer instead, by the reason", () => {
    expect(whyNotHere({ ...here, id: "8xqk3b1zwtrd5mfy6nqpe4hc1o" })).toContain("answered in the chat")
    expect(whyNotHere({ ...here, consoleAnswer: undefined })).toBe(ANSWER_IN_MATTERMOST)
    expect(whyNotHere({ ...here, consoleAnswer: false, cut: true })).toContain("whole wording")
    expect(whyNotHere({ ...here, consoleAnswer: false, agentGone: true })).toContain("gone")
    expect(whyNotHere({ ...here, consoleAnswer: false })).toContain("release")
    // asked in the lobby or a guest channel: a person's answer right covers only the agent's home
    expect(whyNotHere({ ...here, consoleAnswer: false, outsideHome: true })).toContain("outside the agent's home")
    const html = unfolded({ ...here, consoleAnswer: false, cut: true })
    expect(html.match(/<button type="button" disabled/g)).toHaveLength(2)
    expect(html).toContain("Disabled: the console does not hold this ask")
  })

  it("maps a position to the protocol's choice", () => {
    expect(choiceOf(["go", "no-go"], 0)).toBe("go")
    expect(choiceOf(["Yes", "No"], 1)).toBe("no")
    expect(choiceOf(["a", "b", "c"], 2)).toBe("C")
    expect(choiceOf(["a", "b", "c", "d"], 0)).toBe("A")
  })

  it("names every refusal the server gives in words", () => {
    for (const state of ["body", "media_type", "card", "choice", "ambiguous", "cut", "agent_gone", "agent_release", "expired", "unknown",
                         "rate", "unavailable", "cross_site"]) {
      expect(REFUSED[state]).toBeTruthy()
    }
  })

  it("the mock takes an answer and shows the ask answered with it", async () => {
    const api = mockApi()
    const ask = (await api.asks()).find((a) => a.consoleAnswer === true)!
    expect(await api.answerAsk(ask, "no")).toBe("confirmed")
    const after = (await api.asks()).find((a) => a.id === ask.id)!
    expect(after.end).toBe("answered")
    expect(after.chosen).toBe("no-go")
    expect(canAnswer(after)).toBe(false)
  })
})

describe("the answer buttons' steps (the #601 read): a click sends nothing, Send sends", () => {
  const card = "c".repeat(64)
  const ask: Ask = { ...base, id: "n1:dev:2105", threadId: "n1:dev:2105", answers: ["go", "no-go"],
    cardSha256: card, consoleAnswer: true }
  const spyApi = (answer: () => Promise<"sent" | "confirmed">) => {
    const calls: { ask: Ask; choice: string; proof?: string | null }[] = []
    const api = { ...mockApi(), answerAsk: async (a: Ask, choice: string, proof?: string | null) => {
      calls.push({ ask: a, choice, proof }); return await answer() } } as ConsoleApi
    return { api, calls }
  }
  const noop = () => {}

  it("a pick only marks the answer; Cancel clears it; nothing is sent by either", () => {
    const picked = answerStep(ANSWER_START, { type: "pick", at: 1 })
    expect(picked).toEqual({ picked: 1, card: null, busy: false, outcome: null })
    expect(answerStep(picked, { type: "cancel" })).toEqual(ANSWER_START)
    const html = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]} state={picked}
      onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).toContain('aria-pressed="true"')
    expect(html).toContain("Send “no-go”?")
    expect(renderToStaticMarkup(<AnswerView answers={["go", "no-go"]} state={ANSWER_START}
      onPick={noop} onSend={noop} onCancel={noop} />)).not.toContain(">Send<")
  })

  it("#1767: while the ask's class is not known its yes is disabled, without a word; its no is not", () => {
    const buttons = (a: Ask) => renderToStaticMarkup(<Unfolded api={mockApi()} ask={a} fresh={0} onThread={noop} onOpenThread={() => {}} />)
      .match(/<button[^>]*aria-pressed[^>]*>.*?<\/button>/g) ?? []
    const [yes, no] = buttons({ ...ask, classPending: true })
    expect(yes).toContain('disabled=""')
    expect(no).not.toContain("disabled")
    for (const b of buttons(ask)) expect(b).not.toContain("disabled")   // the card read: both are offered
    const all = buttons({ ...ask, classPending: true, answers: ["Merge", "Wait"] })
    expect(all).toHaveLength(2)
    for (const b of all) expect(b).toContain('disabled=""')
    expect(renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...ask, classPending: true }} fresh={0} onThread={noop} onOpenThread={() => {}} />))
      .not.toContain("asks__why")
  })

  it("#1767: a class that does not come says where to answer after 30 s, not before, and enables nothing", () => {
    vi.useFakeTimers()
    try {
      const api = mockApi()
      const pending = () => renderToStaticMarkup(<Unfolded api={api} ask={{ ...ask, classPending: true }} fresh={0}
        onThread={noop} onOpenThread={() => {}} />)
      expect(pending()).not.toContain("asks__why")
      vi.advanceTimersByTime(CLASS_WAIT_MS - 1)
      expect(pending()).not.toContain("asks__why")
      vi.advanceTimersByTime(1)   // the row folded and unfolded again counts on
      const late = pending()
      expect(late).toContain("“go” is disabled: answer at the agent&#x27;s terminal.")   // the no still goes
      expect(renderToStaticMarkup(<Unfolded api={api} ask={{ ...ask, id: "n1:dev:9", classPending: true,
        answers: ["Merge", "Wait"] }} fresh={0} onThread={noop} onOpenThread={() => {}} />)).not.toContain("asks__why")     // another ask: its own 30 s
      expect(late).toMatch(/<button[^>]*disabled=""[^>]*aria-pressed/)
      expect(renderToStaticMarkup(<Unfolded api={api} ask={ask} fresh={0} onThread={noop} onOpenThread={() => {}} />)).not.toContain("asks__why")
    } finally { vi.useRealTimers() }
  })

  it("#1767: \"Yes, and accept tasks …\" waits for the class too", () => {
    const offer = { owner: "bob", home: "dev", go: noop }
    const followButton = (held: boolean) => renderToStaticMarkup(<AnswerView answers={["go", "no-go"]}
      state={ANSWER_START} follow={{ offer, picked: false }} held={held ? (at) => at === 0 : undefined}
      onPick={noop} onSend={noop} onCancel={noop} />).match(/<button[^>]*><span>Yes, and accept/)?.[0]
    expect(followButton(true)).toContain('disabled=""')
    expect(followButton(false)).not.toContain("disabled")
  })

  it("#1767: a sent line stays when the row is unfolded again, while the card is the same, and one can answer again", async () => {
    const { api } = spyApi(async () => "sent")
    await sendAnswer(api, ask, ["go", "no-go"], 0, card)
    const unfolded = (a: Ask) => renderToStaticMarkup(<Unfolded api={api} ask={a} fresh={0} onThread={noop} onOpenThread={() => {}} />)
    expect(unfolded(ask)).toContain("The agent has not shown it yet")
    expect(unfolded(ask)).not.toContain('disabled=""')
    expect(unfolded({ ...ask, cardSha256: "d".repeat(64) })).not.toContain("The agent has not shown it yet")
    expect(unfolded({ ...ask, id: "n1:dev:2106" })).not.toContain("The agent has not shown it yet")
  })

  it("a send under way shows Sending… in place of the buttons and ignores a pick or a Cancel", () => {
    const busy = answerStep(answerStep(ANSWER_START, { type: "pick", at: 0 }), { type: "sending" })
    expect(busy.busy).toBe(true)
    expect(answerStep(busy, { type: "pick", at: 1 })).toBe(busy)
    expect(answerStep(busy, { type: "cancel" })).toBe(busy)
    const html = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]} state={busy}
      onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).not.toContain("<button")   // #1598: the buttons give way
    expect(html).toContain('role="status" tabindex="-1"><p class="small muted">Sending…</p>')
    const sent = answerStep(busy, { type: "done", outcome: { kind: "sent" } })
    expect(answerStep(sent, { type: "pick", at: 1 })).toBe(sent)     // one went out: no second pick
  })

  it("Send sends the picked choice with the server's card hash, unchanged", async () => {
    const { api, calls } = spyApi(async () => "confirmed")
    expect(await sendAnswer(api, ask, ["go", "no-go"], 1)).toEqual({ kind: "confirmed" })
    expect(calls).toHaveLength(1)
    expect(calls[0].choice).toBe("no")
    expect(calls[0].ask.cardSha256).toBe(card)
    expect(await sendAnswer(api, { ...ask, answers: ["a", "b", "c"] }, ["a", "b", "c"], 2))
      .toEqual({ kind: "confirmed" })
    expect(calls[1].choice).toBe("C")
  })

  it("RT-6.56: an ask without a class is answered as before, no gesture and no proof; a classed yes carries its proof", async () => {
    const { api, calls } = spyApi(async () => "sent")
    const sign = vi.fn(async () => "PROOF")
    expect(await sendAnswer(api, ask, ["go", "no-go"], 0)).toEqual({ kind: "sent" })   // the page passes no signer for it
    expect(calls[0].proof).toBeNull()
    expect(sign).not.toHaveBeenCalled()
    const typed = { ...ask, typed: { class: "effect" as const, action: "merge", object: "o/r#1", scope: "PR 1", agent: "a" } }
    expect(await sendAnswer(api, typed, ["go", "no-go"], 0, null, sign)).toEqual({ kind: "sent" })
    expect(sign).toHaveBeenCalledWith("go", card)
    expect(calls[1].proof).toBe("PROOF")
  })

  it("RT-6.56: a gesture that did not happen sends nothing", async () => {
    const { api, calls } = spyApi(async () => "sent")
    const out = await sendAnswer(api, ask, ["go", "no-go"], 0, null, async () => { throw new Error("no gesture was made") })
    expect(out).toMatchObject({ kind: "refused", text: expect.stringContaining("not signed") })
    expect(calls).toHaveLength(0)
  })

  it("a login too old to answer: \"Log in again\" stands in place of the buttons (dembaca, 2026-12-07)", () => {
    const login = { stale: true, href: "/login?fresh=1" }
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...ask, decision: "Merge PR 118" }}
      fresh={0} onThread={noop} onOpenThread={() => {}} login={login} />)
    expect(html).toContain("Log in again to answer")
    expect(html).toContain("its right to answer has ended")
    expect(html).toContain('<a class="asks__login-go" href="/login?fresh=1">Log in again</a>')
    expect(html).not.toContain(">go</span>")
    expect(html).not.toMatch(/<button[^>]*aria-pressed/)        // no answer button at all
    expect(html).toContain("This counts as your approval of:")    // what it would approve stays readable
    // a fresh login: the buttons, no panel
    const fresh = renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onThread={noop} onOpenThread={() => {}}
      login={{ stale: false, href: "/login?fresh=1" }} />)
    expect(fresh).toMatch(/<button[^>]*aria-pressed="false"/)
    expect(fresh).not.toContain("Log in again")
    // an ask the console may not answer keeps its disabled buttons and their reason
    const elsewhere = renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...ask, consoleAnswer: false }}
      fresh={0} onThread={noop} onOpenThread={() => {}} login={login} />)
    expect(elsewhere).not.toContain("Log in again")
    expect(elsewhere).toContain("Disabled:")
  })

  it("every group of answer buttons looks disabled while an answer is sent, the primary one too (#1568)", () => {
    const at = (rule: string): number => css.indexOf(`\n${rule} {`)
    for (const group of [".asks__foreign-buttons", ".asks__confirm"]) {
      const rule = css.slice(at(`${group} button:disabled`)).split("}")[0]
      expect(at(`${group} button:disabled`)).toBeGreaterThan(at(`${group} button`)) // the plain rule sets the hand cursor
      expect(rule).toContain("opacity: .55")
      expect(rule).toContain("cursor: not-allowed")
    }
    // it stands beside the disabled rule and must not take the look back
    const yes = css.slice(at(".asks__foreign-buttons .asks__foreign-yes")).split("}")[0]
    expect(yes).toContain("--accent")
    expect(yes).not.toMatch(/opacity|cursor/)
  })

  it("the panel is prominent: an inverse button and a marked edge", () => {
    expect(css).toMatch(/\.asks__login \{[^}]*border-left: 4px solid var\(--ask-fill\)/)
    expect(css).toMatch(/\.asks__login-go \{[^}]*background: var\(--btn\)/)
  })

  it("a stale login shows the link to log in again; another refusal its words", async () => {
    const stale = await sendAnswer(spyApi(async () => {
      throw new AnswerRefused("login_stale", 403, "/login?fresh=1") }).api, ask, ["go", "no-go"], 0)
    expect(stale).toMatchObject({ kind: "refused", login: "/login?fresh=1" })
    const html = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]}
      state={{ ...ANSWER_START, outcome: stale }} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).toContain('href="/login?fresh=1"')
    expect(html).toContain('role="alert"')
    const card409 = await sendAnswer(spyApi(async () => {
      throw new AnswerRefused("card", 409) }).api, ask, ["go", "no-go"], 0)
    expect(card409).toEqual({ kind: "refused", login: null, text: REFUSED.card })
    // #1088: the bus refused it within the login's window: no login link, answer in the chat
    // a trust that came only just now: the login link, but never the page's stale gate (login null)
    const noRight = await sendAnswer(spyApi(async () => {
      throw new AnswerRefused("no_right", 403, "/login?fresh=1") }).api, ask, ["go", "no-go"], 0)
    expect(noRight).toEqual({ kind: "refused", login: null, again: "/login?fresh=1", text: REFUSED.no_right })
    expect(REFUSED.no_right).toContain("in the chat")
    expect(REFUSED.no_right).toContain("log in again")
    const shown = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]}
      state={{ ...ANSWER_START, outcome: noRight }} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(shown).toContain('href="/login?fresh=1"')
  })

  it("a 401 says the session ended; a network failure says it may not have gone", async () => {
    const gone = await sendAnswer(spyApi(async () => { throw new SignedOutError() }).api,
                                  ask, ["go", "no-go"], 0)
    expect(gone).toMatchObject({ kind: "refused" })
    expect((gone as { text: string }).text).toContain("session ended")
    const lost = await sendAnswer(spyApi(async () => { throw new TypeError("fetch failed") }).api,
                                  ask, ["go", "no-go"], 0)
    expect(lost.kind).toBe("unsure")
    const html = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]}
      state={{ ...ANSWER_START, outcome: lost }} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).toContain('role="status"')
    expect(html).toContain("may not have been sent")
  })

  it("a new card clears a pick made on the old one; Send sends the hash the pick was made on", async () => {
    const other = "b".repeat(64)
    const picked = answerStep(ANSWER_START, { type: "pick", at: 0, card })
    expect(picked).toMatchObject({ picked: 0, card })
    expect(answerStep(picked, { type: "card", card })).toBe(picked)            // the same card: kept
    expect(answerStep(picked, { type: "card", card: other })).toEqual(ANSWER_START)   // decide again
    const busy = answerStep(picked, { type: "sending" })
    expect(answerStep(busy, { type: "card", card: other })).toBe(busy)        // a send under way stays
    // The page re-read the ask with new wording before Send: the pick's hash goes out, so the
    // server refuses the stale card instead of the person approving wording they never saw.
    const { api, calls } = spyApi(async () => "sent")
    await sendAnswer(api, { ...ask, cardSha256: other }, ["go", "no-go"], 0, card)
    expect(calls[0].ask.cardSha256).toBe(card)
  })

  it("a held Enter does not click Send: its repeat is ignored", () => {
    const pressed = { repeat: true, prevented: false, preventDefault() { this.prevented = true } }
    holdKeyRepeat(pressed)
    expect(pressed.prevented).toBe(true)
    const once = { repeat: false, prevented: false, preventDefault() { this.prevented = true } }
    holdKeyRepeat(once)
    expect(once.prevented).toBe(false)
    const html = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]}
      state={answerStep(ANSWER_START, { type: "pick", at: 0 })} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).toContain(">Send<")
  })

  it("the result names the operator the answer goes out as; the confirm step is only the question; the outcome region is there from the start", () => {
    const html = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]} who="ann"
      state={answerStep(ANSWER_START, { type: "pick", at: 0 })} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).toContain("Send “go”?")
    // dembaca, 2026-12-21: the sentence was wrong once a signing key is active
    expect(html).not.toContain("It goes out as")
    expect(html).not.toContain("counts like your reaction")
    const sent = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]} who="ann"
      state={{ ...ANSWER_START, outcome: { kind: "sent" } }} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(sent).toContain("Sent as ann.")
    const empty = renderToStaticMarkup(<AnswerView answers={["go", "no-go"]}
      state={ANSWER_START} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(empty).toContain('role="status" tabindex="-1"')
  })

  it("two answers with the same text are two buttons", () => {
    const html = renderToStaticMarkup(<AnswerView answers={["same", "same", "other"]}
      state={ANSWER_START} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html.match(/aria-pressed/g)).toHaveLength(3)
  })
})


describe("Asks grouped by home, repo or owner (#800)", () => {
  const a = (id: string, over: Partial<Ask> = {}): Ask => ({ ...base, id, threadId: id, forMe: false, ...over })
  const rows = [
    a("1", { home: "ops", repo: "acme/infra", owner: "carol" }),
    a("2", { home: "dev", repo: null, owner: "dion" }),
    a("3", { home: "web", repo: "acme/bus", owner: "dion", forMe: true }),
    a("4", { home: "dev", repo: "acme/bus", owner: null, forMe: true, end: "answered" }),
  ]

  it("keys an ask by its home, repo or owner, the missing ones under no repo or no owner", () => {
    expect(askGroup(rows[0], "home")).toEqual(["ops", "ops"])
    expect(askGroup(rows[1], "repo")).toEqual(["", "no repo"])
    expect(askGroup({ home: "x" }, "owner")).toEqual(["", "no owner"])  // a server before 0.117.0
    expect(askGroup(rows[0], "none")).toEqual(["all", "All asks"])
  })

  it("puts the groups with an ask that waits on you first, then by name, keeping the rows' order", () => {
    expect(groupAsks(rows, "home").map((g) => [g.label, g.asks.map((x) => x.id)])).toEqual([
      ["web", ["3"]], ["dev", ["2", "4"]], ["ops", ["1"]],  // an answered ask for you waits on nobody
    ])
    expect(groupAsks(rows, "owner").map((g) => g.label)).toEqual(["dion", "carol", "no owner"])
  })

  it("folds a group the operator folded, never one with an ask for them or the linked ask", () => {
    const [web, dev] = groupAsks(rows, "home")
    const folded = { ...DEFAULT_PREFS, asksFolded: { [askFoldKey("home", "web")]: true, [askFoldKey("home", "dev")]: true } }
    expect(askGroupFolded(DEFAULT_PREFS, dev, null)).toBe(false)
    expect(askGroupFolded(folded, dev, null)).toBe(true)
    expect(askGroupFolded(folded, web, null)).toBe(false)  // waits on you
    expect(askGroupFolded(folded, dev, askKey(rows[1]))).toBe(false)  // the ask a link pointed at
    expect(askGroupFolded({ ...folded, asksBy: "repo" }, dev, null)).toBe(false)  // per grouping
  })

  it("draws the Group by control, the groups with their counts, and a folded group without rows", () => {
    const prefs = { ...DEFAULT_PREFS, asksFolded: { [askFoldKey("home", "ops")]: true } }
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={rows} onOpenThread={() => {}} onThread={() => {}} prefs={prefs} />)
    expect(html).toContain('aria-label="Group the asks by"')
    expect(html).toMatch(/aria-pressed="true"[^>]*>Home</)
    expect(html).toMatch(/aria-label="web".*1 ask · <span class="chip chip--for-me">1 for you/)
    expect(html).toMatch(/aria-label="ops"><button type="button" class="asks__group-head" aria-expanded="false"/)
    expect(html.indexOf('aria-label="web"')).toBeLessThan(html.indexOf('aria-label="dev"'))
    const none = renderToStaticMarkup(<Asks api={mockApi()} asks={rows} onOpenThread={() => {}} onThread={() => {}}
      prefs={{ ...DEFAULT_PREFS, asksBy: "none" }} />)
    expect(none).not.toContain("asks__group-head")
    // cqv6's nits: a held group's button is off and says why; the repo grouping names whose word it is
    expect(html).toMatch(/aria-label="web"><button type="button" class="asks__group-head" aria-expanded="true" disabled="" title="Stays open/)
    const byRepo = renderToStaticMarkup(<Asks api={mockApi()} asks={rows} onOpenThread={() => {}} onThread={() => {}}
      prefs={{ ...DEFAULT_PREFS, asksBy: "repo" }} />)
    expect(byRepo).toContain('title="The repository each agent states itself"')
  })
})

describe("the Asks page's filter (open / answered / all)", () => {
  const done: Ask = { ...base, id: "a2", threadId: "a2", need: "Already settled?", end: "answered" }
  const late: Ask = { ...base, id: "a3", threadId: "a3", need: "Too late?", end: "expired" }
  const page = (state: "open" | "answered" | "all", focus: { id: string } | null = null) =>
    renderToStaticMarkup(<Asks api={mockApi()} asks={[base, done, late]} onOpenThread={() => {}} onThread={() => {}} focus={focus}
      prefs={{ ...DEFAULT_PREFS, asksState: state }} />)

  it("open is the default and shows the open ones, the expired ones only as a folded section", () => {
    expect(DEFAULT_PREFS.asksState).toBe("open")
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[base, done, late]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html).toContain("Ship it?")
    expect(html).toContain(">Expired</span>")
    expect(html).not.toContain("Too late?")
    expect(html).not.toContain("Already settled?")
  })

  it("answered shows only the answered ones, all shows every ask", () => {
    const answered = page("answered")
    expect(answered).toContain("Already settled?")
    expect(answered).not.toContain("Ship it?")
    expect(answered).not.toContain("Expired")
    const all = page("all")
    for (const text of ["Ship it?", "Already settled?", ">Expired</span>"]) expect(all).toContain(text)
  })

  it("the count in the head stays the open ones whatever the filter", () => {
    for (const state of ["open", "answered", "all"] as const) expect(page(state)).toContain(">1 open<")
  })

  it("a link's ask is shown whatever the filter says", () => {
    expect(page("open", { id: "a2" })).toContain("Already settled?")
  })

  it("an empty answer says which filter found none", () => {
    const none = (state: "open" | "answered" | "all", asks: Ask[]) =>
      renderToStaticMarkup(<Asks api={mockApi()} asks={asks} onOpenThread={() => {}} onThread={() => {}} prefs={{ ...DEFAULT_PREFS, asksState: state }} />)
    expect(none("answered", [base])).toContain("No ask is answered.")
    expect(none("open", [done])).toContain("No ask is open.")
    expect(none("all", [])).toContain("No ask.")
  })

  it("counts open permission prompts as the tab does, and then never says no ask is open", () => {
    const page = (state: "open" | "answered" | "all", asks: Ask[]) => renderToStaticMarkup(<Asks api={mockApi()} asks={asks}
      onOpenThread={() => {}} onThread={() => {}} waitingPrompts={2} prefs={{ ...DEFAULT_PREFS, asksState: state }} />).replaceAll("<!-- -->", "")
    for (const state of ["open", "all"] as const) {
      expect(page(state, [])).toContain(">2 open</span>")
      expect(page(state, [])).not.toMatch(/No ask|aria-label="Asks"/)
    }
    expect(page("open", [base])).toContain(">3 open</span>")
    expect(page("answered", [])).toContain("No ask is answered.")
  })

  it("on a phone shows the age, and the thread button in its own size", () => {
    const narrow = css.slice(css.indexOf("@media (max-width: 799px)"), css.indexOf("/* the thread drawer"))
    expect(narrow).not.toContain("asks__age")
    expect(narrow).toContain(".asks__main { grid-column: 1 / -1; }")
    expect(narrow).toContain(".asks__thread { grid-column: 3; justify-self: end; }")
  })

  it("the three buttons say Show and which is on", () => {
    const html = page("answered")
    expect(html).toContain('aria-label="Show the asks"')
    expect(html).toMatch(/aria-pressed="true"[^>]*>Answered</)
    expect(inState(done, "open")).toBe(false)
    expect(inState(late, "open")).toBe(false)
    expect(inState(late, "answered")).toBe(false)
  })
})

describe("the expired asks, a folded section below the open ones (#1820, RT-6.43 step 6)", () => {
  const late: Ask = { ...base, id: "e1", threadId: "e1", home: "web", need: "Too late?", end: "expired", at: 1_000 }
  const later: Ask = { ...late, id: "e2", threadId: "e2", home: "ops", need: "Later still?", at: 2_000, forMe: false, agentGone: true }
  const page = (asks: Ask[], focus: { id: string } | null = null, state: "open" | "answered" | "all" = "open") =>
    renderToStaticMarkup(<Asks api={mockApi()} asks={asks} onOpenThread={() => {}} onThread={() => {}} focus={focus}
      prefs={{ ...DEFAULT_PREFS, asksState: state }} />)
  const section = (html: string) => html.slice(html.indexOf('aria-label="Expired asks"'))

  it("is folded with its count, below the open ones, and gone without an expired ask", () => {
    const html = page([late, base, later])
    expect(html).toContain('aria-label="Expired asks"')
    expect(html.indexOf("Ship it?")).toBeLessThan(html.indexOf('aria-label="Expired asks"'))
    expect(section(html)).toMatch(/aria-expanded="false".*>Expired<\/span><span class="num muted small">2<\/span>/)
    expect(section(html)).not.toContain("asks__row")
    expect(page([base])).not.toContain("Expired")
  })

  it("counts in no group, not as open and not as for you", () => {
    const html = page([base, { ...late, home: base.home }])
    expect(html).toContain(">1 open<")
    expect(html).toMatch(/1 ask · <span class="chip chip--for-me">1 for you/)
    expect(page([late])).toContain(">0 open<")
    expect(page([late])).toContain("No ask is open.")
    expect(page([late], null, "all")).not.toContain("No ask")
  })

  it("opens for a link to an ask in it, under every filter, its rows flat and the newest first", () => {
    for (const state of ["open", "all"] as const) {
      const open = section(page([base, late, later], { id: "e1" }, state))
      expect(open).toMatch(/^[^>]*><button[^>]*aria-expanded="true"/)
      expect(open.indexOf("Later still?")).toBeLessThan(open.indexOf("Too late?"))
      expect(open).not.toContain("asks__group\"")
      expect(open).toMatch(/asks__item--focus" aria-current="true"/)
      expect(open).toContain("Chat with agent")          // the link's row unfolds as ever
      expect(open).toContain("Thread, n/a posts, 0 new")
    }
    const answered = section(page([base, late, later], { id: "e1" }, "answered"))
    expect(answered).toContain("Too late?")
    expect(answered).not.toContain("Later still?")
    expect(section(page([base, late], { id: base.id }))).toContain('aria-expanded="false"')  // a link elsewhere
  })

  it("marks its rows neither for you nor may answer, open or expired; away stays", () => {
    const open = section(page([{ ...late, forMe: null }, later, { ...late, id: "e3" }], { id: "e2" }))
    expect(open.match(/asks__row/g)).toHaveLength(3)
    for (const chip of ["chip--for-me", "chip--may-answer", "chip--open", ">expired<", ">n/a<"]) expect(open).not.toContain(chip)
    expect(open).toContain(">away</span>")
  })

  it("goes by the server's word alone: an old open ask stays open, no ask is ever left out", () => {
    const old: Ask = { ...base, id: "o1", threadId: "o1", at: 1_000 }
    const all = [old, late, { ...base, id: "d1", end: "answered" as const }]
    expect(shownAsks(all, "open", null)).toEqual({ rows: [old], expired: [late] })
    const { rows, expired } = shownAsks(all, "all", null)
    expect([...rows, ...expired]).toHaveLength(all.length)
  })

  it("stays as the person set it; a link opens it until they fold it under that link", () => {
    expect(expiredOpen({ open: false, link: null }, null)).toBe(false)
    expect(expiredOpen({ open: true, link: null }, null)).toBe(true)
    expect(expiredOpen({ open: false, link: null }, "a/e1")).toBe(true)
    expect(expiredOpen({ open: false, link: "a/e1" }, "a/e1")).toBe(false)
    expect(expiredOpen({ open: false, link: "a/e1" }, "a/e2")).toBe(true)
  })
})

describe("An unsigned answer in the chat (#1265, RT-6.11 step 11)", () => {
  const hinted: Ask = { ...base, unsignedReaction: { emoji: "+1", at: Date.now() - 30_000 } }

  it("says on the row and on the unfolded card that the 👍 counts only signed, and still offers the signed answer", () => {
    const row = renderToStaticMarkup(<Asks api={mockApi()} asks={[hinted]} onOpenThread={() => {}} onThread={() => {}} />)
    expect(row).toContain("👍 unsigned")
    const card = renderToStaticMarkup(<Unfolded api={mockApi()} ask={hinted} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)
    expect(card).toContain("👍 in Mattermost, unsigned: sign here.")
    expect(card).toContain(UNSIGNED_NOTE)
  })

  it("shows nothing for an ask without a hint, an answered one, or from a server before 0.131.0", () => {
    expect(renderToStaticMarkup(<Asks api={mockApi()} asks={[base]} onOpenThread={() => {}} onThread={() => {}} />)).not.toContain("unsigned")
    const done = { ...hinted, end: "answered" as const }
    expect(renderToStaticMarkup(<Unfolded api={mockApi()} ask={done} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)).not.toContain("unsigned: sign here")
  })

  it("is a note and never an answer: the hint changes what can be answered not at all", () => {
    expect(canAnswer({ ...hinted, consoleAnswer: true, cardSha256: "a".repeat(64) })).toBe(canAnswer({ ...base, consoleAnswer: true, cardSha256: "a".repeat(64) }))
    expect(unsignedMark("+1")).toBe("👍")
    expect(unsignedMark("-1")).toBe("👎")
    expect(unsignedMark("")).toBe("A reply")
  })
})

describe("The host refused the signature (#1881, RT-6.56 step 5b)", () => {
  const refused = (rule: string): Ask => ({ ...base, refused: rule, refusedAt: 1_767_000_000 })
  const unfolded = (ask: Ask) =>
    renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)

  it("says under the answer buttons, in one sentence by rule, what the person can do next", () => {
    const card = (rule: string) => unfolded(refused(rule))
    expect(card("card")).toContain("The question changed. It will be asked again.")
    for (const rule of ["not-pinned", "signer"]) {
      expect(card(rule)).toContain("This agent&#x27;s host does not count your passkey for approvals.")
    }
    expect(card("certificate")).toContain("Sign in to the console again, then answer once more.")
    expect(card("iat-future")).toContain("The clocks differ. Try again in a minute.")
  })

  it("stands after the answer box and before the chat button, drawn as a note", () => {
    const html = unfolded(refused("card"))
    expect(html).toContain('class="asks__refused" role="note"')
    expect(html.indexOf("asks__refused")).toBeGreaterThan(html.indexOf("asks__answers"))
    expect(html.indexOf("asks__refused")).toBeLessThan(html.indexOf("Chat with agent"))
  })

  it("says nothing for a rule this console does not know, an ask without a note, or one no longer open", () => {
    expect(refusedText("mood")).toBeNull()
    expect(refusedText(undefined)).toBeNull()
    expect(unfolded(refused("mood"))).not.toContain("asks__refused")
    expect(unfolded(base)).not.toContain("asks__refused")
    expect(unfolded({ ...refused("card"), end: "answered" as const })).not.toContain("The question changed.")
  })

  it("gives the buttons back after an answer this box sent: the host refused it, so the person answers again", () => {
    const sent = answerStep(answerStep(answerStep(ANSWER_START, { type: "pick", at: 0 }), { type: "sending" }),
      { type: "done", outcome: { kind: "sent" }, choice: "go" })
    expect(answerStep(sent, { type: "pick", at: 0 })).toBe(sent)   // locked, as after every answer
    const told = answerStep(sent, { type: "refused" })
    expect(told).toEqual(ANSWER_START)
    expect(answerStep(told, { type: "pick", at: 0 })).toMatchObject({ picked: 0 })
    const busy = answerStep(answerStep(ANSWER_START, { type: "pick", at: 0 }), { type: "sending" })
    expect(answerStep(busy, { type: "refused" })).toMatchObject({ busy: true, picked: 0 })   // a send under way keeps its lock
    const served = answerStep(sent, { type: "server", sent: true, answer: "go" })
    expect(answerStep(served, { type: "refused" })).toBe(served)   // an ended agent's ask: the server's word stays
  })

  it("remembers a refusal read while the send still runs, and gives the buttons back once the send ends", () => {
    const busy = answerStep(answerStep(ANSWER_START, { type: "pick", at: 0 }), { type: "sending" })
    const told = answerStep(busy, { type: "refused" })
    expect(told).toMatchObject({ busy: true, picked: 0 })          // the send under way keeps its lock
    const ended = answerStep(told, { type: "done", outcome: { kind: "sent" }, choice: "go" })
    expect(ended).toEqual(ANSWER_START)
    expect(answerStep(ended, { type: "pick", at: 0 })).toMatchObject({ picked: 0 })
    const failed = answerStep(told, { type: "done", outcome: { kind: "refused", login: null, text: "Not sent." } })
    expect(failed).toMatchObject({ busy: false, outcome: { kind: "refused" } })   // a send that failed says so
    const later = answerStep(answerStep(answerStep(failed, { type: "pick", at: 0 }), { type: "sending" }),
      { type: "done", outcome: { kind: "sent" }, choice: "go" })
    expect(later).toMatchObject({ outcome: { kind: "sent" } })     // the old refusal frees no later answer
  })

  it("is a note and never an answer: what can be answered stays as the server said", () => {
    const answerable = { ...base, consoleAnswer: true, cardSha256: "a".repeat(64) }
    expect(canAnswer({ ...refused("signer"), ...answerable })).toBe(canAnswer(answerable))
  })
})

describe("What the asking server set in the agent's place (#1379, RT-6.11 step 9)", () => {
  it("stands first in the context, in view above the buttons and outside the closed Details", () => {
    const note = 'Action set by the server: merge (from "merge" in the ask; the agent said write).'
    const set = { ...base, consoleAnswer: true, cardSha256: "a".repeat(64), context: `${note}\n\nThe review is done.`,
      typed: { class: "effect" as const, action: "merge", object: "o/r#1", scope: "PR 1", agent: "a" } }
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={set} fresh={0} onOpenThread={() => {}} onThread={() => {}} />)
      .replace(/&quot;/g, '"')
    const at = html.indexOf(note)
    expect(at).toBeGreaterThan(html.indexOf("Context"))
    expect(at).toBeLessThan(html.indexOf("The review is done."))
    expect(at).toBeLessThan(html.indexOf("<button"))
    expect(html).toContain("<details")
    expect(at).toBeLessThan(html.indexOf("<details"))
  })
})

describe("The details under an approval's signing hint (dembaca, 2026-12-21)", () => {
  it("class, action, object, scope and agent sit under a closed Details; the hint stays in view", () => {
    const typed = { ...base, typed: { class: "effect" as const, action: "merge", object: "o/r#1", scope: "PR 1", agent: "a" } }
    const html = renderToStaticMarkup(<AskSigns ask={typed} pick={null} />)
    expect(html).toContain("A yes here is signed by your session key")
    expect(html.indexOf("A yes here")).toBeLessThan(html.indexOf("<details"))
    expect(html).toMatch(/<details class="ask__details"><summary>Details<\/summary><dl class="ask__signed"/)
    expect(html).not.toMatch(/<details[^>]*\sopen/)     // closed by default
    for (const v of ["Action", "merge", "o/r#1", "PR 1"]) expect(html).toContain(v)
    expect(renderToStaticMarkup(<AskSigns ask={base} pick={null} />)).not.toContain("<details")
  })
})

describe("the note of an ask Mattermost is enough for (#1493)", () => {
  const note = (until: number | null) => renderToStaticMarkup(<WaivedNote waived={{ until }} />)

  it("is a grey chip without an end that is soon", () => {
    expect(note(null)).toContain('<span class="chip">approval in Mattermost is enough</span>')
    expect(renderToStaticMarkup(<WaivedNote waived={null} />)).toBe("")
  })

  it("names the end and leads to the Manage page", () => {
    const html = note(Date.UTC(2026, 8, 3, 12) / 1000)
    expect(html).toContain('<a class="term-soon" href="?view=homes">')
    expect(html).toContain("approval in Mattermost is enough until 3 Sept</a>")
    // app.css keeps .term-soon on one line: at an ask it wraps, or a phone's row is too narrow for it
    expect(css).toMatch(/\.asks__waived \.term-soon \{[^}]*max-width: 100%;[^}]*white-space: normal/)
  })
})
