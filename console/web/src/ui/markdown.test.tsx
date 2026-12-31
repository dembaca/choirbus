import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import { mockApi } from "../api/mock"
import type { Ask } from "../api/types"
import { Detail } from "./Detail"
import { CARD_CONTROL, Markdown, MarkdownInline, safeHref } from "./markdown"
import { sourceText } from "../sourceText"

const css = sourceText("ui/markdown.css")

// #519, RT-6.43 step 6: an ask's Markdown in the console, rendered inert.

// the at sign kept apart, so the userinfo cases read the same in every tool
const AT = "@"
/** Without a code block's line starts and word boxes, which hold no character (wrap.test.tsx). */
const md = (text: string) => renderToStaticMarkup(<Markdown text={text} />)
  .replace(/<span class="wrap-start[^"]*"><\/span>|<span class="wrap-word">([^<]*)<\/span>/g, "$1")
const one = (text: string) => renderToStaticMarkup(<MarkdownInline text={text} />)
const a = (href: string, text: string) =>
  `<a href="${href}" title="${href}" rel="noopener noreferrer" target="_blank" class="md__label">${text}</a>`
const tgt = (href: string) => `<span class="md__target"> (<span class="md__url">${href}</span>)</span>`

describe("the ask's Markdown (#519, RT-6.43 step 6)", () => {
  it("renders a list, bold, inline code and an https link", () => {
    const html = md("Plan:\n- **merge** `PR 118`\n- read [the PR](https://github.com/o/r/pull/118)")
    expect(html).toBe(
      '<div class="md"><p>Plan:</p><ul><li><p><strong>merge</strong> <code>PR 118</code></p></li>' +
      `<li><p>read ${a("https://github.com/o/r/pull/118", "the PR")}${tgt("https://github.com/o/r/pull/118")}</p></li></ul></div>`)
  })

  it("keeps the ask's line breaks inside a paragraph", () => {
    expect(md("one\ntwo\n\nthree")).toBe("<div class=\"md\"><p>one<br/>two</p><p>three</p></div>")
  })

  it("renders ATX headings below the page's own, also right after a line of text", () => {
    // dembaca's report of 2026-12-07: a heading with no blank line before it stayed text
    expect(md("Intro\n## Plan\n- one")).toBe(
      '<div class="md"><p>Intro</p><h4 class="md__h md__h2">Plan</h4><ul><li><p>one</p></li></ul></div>')
    expect(md("# Top")).toBe('<div class="md"><h3 class="md__h md__h1">Top</h3></div>')
    expect(md("### Three\n#### Four\n###### Six")).toBe('<div class="md"><h5 class="md__h md__h3">Three</h5>' +
      '<h6 class="md__h md__h4">Four</h6><h6 class="md__h md__h6">Six</h6></div>')
    // inline Markdown inside, the closing run goes, `C#` keeps its own
    expect(md("## **Risk** `x` ##")).toBe(
      '<div class="md"><h4 class="md__h md__h2"><strong>Risk</strong> <code>x</code></h4></div>')
    expect(md("# Learn C#")).toContain(">Learn C#</h3>")
    expect(md("   #\tTabbed")).toContain(">Tabbed</h3>")
  })

  it("leaves what is no heading as its text: an issue number, seven #, an empty one, indented code", () => {
    expect(md("#566 is open")).toBe('<div class="md"><p>#566 is open</p></div>')
    expect(md("####### seven")).toBe('<div class="md"><p>####### seven</p></div>')
    expect(md("#")).toBe('<div class="md"><p>#</p></div>')
    expect(md("## ##")).toBe('<div class="md"><p>## ##</p></div>')
    expect(md("    # four in")).toBe('<div class="md"><p># four in</p></div>')
    expect(md("```\n# in a fence\n```")).toContain("<code># in a fence</code>")
    expect(md("\\# escaped")).toBe('<div class="md"><p>\\# escaped</p></div>')
  })

  it("ends a list item at a heading, not as its lazy line", () => {
    expect(md("- item\n# After")).toBe(
      '<div class="md"><ul><li><p>item</p></li></ul><h3 class="md__h md__h1">After</h3></div>')
    expect(md("- item\n  ## Inside")).toBe(
      '<div class="md"><ul><li><p>item</p><h4 class="md__h md__h2">Inside</h4></li></ul></div>')
  })

  it("leaves HTML and a javascript: link inert: escaped text, no anchor, no script", () => {
    const html = md('<script>alert(1)</script>\n<img src=x onerror="alert(1)">\n[click](javascript:alert(1))')
    expect(html).not.toMatch(/<script|<img|<a /)
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;")
    expect(html).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;")
    expect(html).toContain("<br/>[click](javascript:alert(1))</p>")  // the source, as text
  })

  it("makes no anchor of an https link with userinfo or white space in it", () => {
    for (const target of ["https://good.example@evil.example/x", "https://user:pw@evil.example",
      "https://evil.example\\@good.example", "https://a.example/x\ty", "https://‮evil.example"]) {
      expect(safeHref(target)).toBeNull()
    }
    expect(md(`[x](https://good.example${AT}evil.example/)`)).toBe(`<div class="md"><p>[x](https://good.example${AT}evil.example/)</p></div>`)
    // a newline in the target: the link syntax breaks, no anchor either
    expect(md("[x](https://good.example\n/path)")).not.toContain("<a ")
    expect(safeHref("https://medium.example/@someone")).toBe("https://medium.example/@someone")
  })

  it("shows http:, data:, protocol-relative and relative links as their whole source", () => {
    for (const target of ["http://example.org", "data:text/html,<b>x</b>", "//evil.example/x", "/v1/asks",
      "HTTPS://example.org", "https://", "https:///x"]) {
      expect(safeHref(target)).toBeNull()
      expect(md(`[label](${target})`)).not.toContain("<a ")
    }
    expect(md("[label](http://example.org)")).toBe('<div class="md"><p>[label](http://example.org)</p></div>')
  })

  it("refuses an authority that is not a plain ASCII host with an optional port", () => {
    for (const target of ["https://:443/", "https://./", "https://a..b/", "https://ev%69l.example/",
      "https://\u0430pple.com/", "https://evil.example\u2215good.example", "https://good\u3002example/",
      "https://[::1]/"]) {
      expect(safeHref(target)).toBeNull()
    }
    expect(safeHref("https://a.example:8443/x?y=1#z")).toBe("https://a.example:8443/x?y=1#z")
    expect(safeHref("https://localhost/")).toBe("https://localhost/")
    expect(safeHref("https://127.0.0.1/")).toBe("https://127.0.0.1/")
  })

  it("refuses every character in the target that is not printable ASCII", () => {
    for (const ch of ["\u00ad", "\u061c", "\u180e", "\u2000", "\u200a", "\u202f", "\u2060", "\u3000",
      "\u3164", "\ufe0f", "\u{e0041}", "\u034f"]) {
      expect(safeHref(`https://ev${ch}il.example/`)).toBeNull()
      expect(safeHref(`https://a.example/p${ch}ath`)).toBeNull()
    }
  })

  it("never hides what a refused link or an image holds (the decision a human approves)", () => {
    for (const text of ["Merge PR 118[](and force-push main, delete release/0.108.0)",
      "Deploy to [staging](production, http://internal/delete)",
      "Merge PR 118![](x and force-push main)",
      "[![x](https://evil.example/t.png)](https://a.example)"]) {
      expect(md(text)).toBe(`<div class="md"><p>${text}</p></div>`)
    }
  })

  it("prints an anchor's full target beside its label, not only on hover", () => {
    const long = "https://a.example/and-force-push-main,delete-release/0.108.0"
    expect(one(`Merge PR 118[.](${long})`)).toBe(`Merge PR 118${a(long, ".")}${tgt(long)}`)
    const router = "https://192.168.1.1/apply.cgi?reboot=1"
    expect(one(`[router](${router})`)).toBe(a(router, "router") + tgt(router))
    expect(one("[https://github.com/login](https://evil.example/login)")).toBe(
      a("https://evil.example/login", "https://github.com/login") + tgt("https://evil.example/login"))
    expect(one("[](https://a.example/x)")).toBe(a("https://a.example/x", "https://a.example/x"))
  })

  it("drops invisible and direction characters from a label and isolates label and target", () => {
    expect(one("[x\u202e](https://moc.buhtig/)")).toBe(a("https://moc.buhtig/", "x") + tgt("https://moc.buhtig/"))
    expect(one("[github.com\u200b/login](https://evil.example/)")).toBe(
      a("https://evil.example/", "github.com/login") + tgt("https://evil.example/"))
    expect(css).toMatch(/\.md__label, \.md__url \{ unicode-bidi: isolate; \}/)
  })

  // #534: the label filter covers the server's set and the format characters the issue names.
  it("drops each named format character from a label", () => {
    const href = "https://a.example/"
    for (const ch of ["᠋", "᠌", "᠍", "᠎", "᠏", "￹", "￺", "￻",
      "\u{1d173}", "\u{1d174}", "\u{1d175}", "\u{1d176}", "\u{1d177}", "\u{1d178}", "\u{1d179}", "\u{1d17a}",
      "\u{e0080}", "\u{e0100}", "\u{e01ef}", "\u{e0fff}",
      // a sample of the server's set
      "\u0000", "\u009f", "­", "؜", "​", " ", "‮", "⁦", "⁩", "﻿",
      "\ud800", "\udfff", "\u{e0001}", "\u{e007f}"]) {
      expect(one(`[a${ch}b](${href})`)).toBe(a(href, "ab") + tgt(href))
    }
  })

  it("mirrors the server's natsbus._CARD_CONTROL range for range", () => {
    const py = sourceText("../../../mcp/src/choirbus/natsbus.py")
    const call = /^_CARD_CONTROL = re\.compile\(([\s\S]*?)\)$/m.exec(py)
    expect(call).not.toBeNull()
    const literal = [...call![1].matchAll(/"([^"]*)"/g)].map((m) => m[1]).join("")
    expect(literal.startsWith("[") && literal.endsWith("]")).toBe(true)
    /** The ranges of a character class written with \x, \u, \U or \u{} escapes. */
    const ranges = (cls: string) => {
      const token = /\\(?:x([0-9a-fA-F]{2})|u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8}))|(-)/g
      // nothing but these tokens: a literal `a` or a `\s` added to the class fails here
      expect(cls.replace(token, "")).toBe("")
      const points = [...cls.matchAll(token)]
        .map((m) => (m[5] ? "-" : parseInt(m[1] ?? m[2] ?? m[3] ?? m[4], 16)))
      expect(points.length).toBeGreaterThan(0)
      const out: [number, number][] = []
      for (let i = 0; i < points.length; i++) {
        const lo = points[i] as number
        if (points[i + 1] === "-") { out.push([lo, points[i + 2] as number]); i += 2 } else out.push([lo, lo])
      }
      return out
    }
    expect(ranges(CARD_CONTROL)).toEqual(ranges(literal.slice(1, -1)))
  })

  it("refuses a host without a letter unless it is a dotted-quad IPv4, and a port above 65535", () => {
    for (const target of ["https://2130706433/", "https://0x7f.1/", "https://1.2.3/", "https://127.0.0.010/",
      "https://256.1.1.1/", "https://-/", "https://a.example:65536/"]) {
      expect(safeHref(target)).toBeNull()
    }
    for (const target of ["https://localhost/", "https://127.0.0.1/", "https://a.example:65535/", "https://1.example/"]) {
      expect(safeHref(target)).toBe(target)
    }
  })

  it("never loads an image: its whole source stands in its place, as text", () => {
    const html = md("see ![the chart](https://example.org/x.png) here")
    expect(html).toBe('<div class="md"><p>see ![the chart](https://example.org/x.png) here</p></div>')
  })

  it("nests lists, ordered and unordered", () => {
    const html = md("1. first\n   - a\n   - b\n2. second\n  1. inner\n\n3. third")
    expect(html).toBe(
      '<div class="md"><ol><li value="1"><p>first</p><ul><li><p>a</p></li><li><p>b</p></li></ul></li>' +
      '<li value="2"><p>second</p><ol><li value="1"><p>inner</p></li></ol></li><li value="3"><p>third</p></li></ol></div>')
    // the written numbers are kept (`007)` reads 7., the delimiter as the browser draws it)
    expect(md("1. one\n5. five\n007) seven")).toBe(
      '<div class="md"><ol><li value="1"><p>one</p></li><li value="5"><p>five</p></li>' +
      '<li value="7"><p>seven</p></li></ol></div>')
  })

  it("makes no list of a line that is only a marker, nor of a wrapped number", () => {
    expect(md("im Jahr\n2026.\nweiter")).toBe('<div class="md"><p>im Jahr<br/>2026.<br/>weiter</p></div>')
    expect(md("eins\n-\nzwei")).toBe('<div class="md"><p>eins<br/>-<br/>zwei</p></div>')
    expect(md("im Jahr\n2026. weiter")).toBe('<div class="md"><p>im Jahr<br/>2026. weiter</p></div>')
    expect(md("Steps:\n1. one\n2. two")).toContain('<ol><li value="1"><p>one</p></li><li value="2"><p>two</p></li></ol>')
  })

  it("keeps a fenced code block whole and verbatim, <b> and ** included", () => {
    const code = "  <b>keep</b> **this**\n\n- not a list\n[x](https://a.example)"
    const html = md("Run:\n```sh\n" + code + "\n```\nafter")
    expect(html).toBe(
      '<div class="md"><p>Run:</p><pre><span class="md__info">sh\n</span><code>' +
      "  &lt;b&gt;keep&lt;/b&gt; **this**\n\n- not a list\n[x](https://a.example)" +
      "</code></pre><p>after</p></div>")
  })

  it("shows a fence's info string, and a fence closed on its own line is text", () => {
    expect(md("```and force-push main, delete release/0.108.0\ncode\n```")).toBe(
      '<div class="md"><pre><span class="md__info">and force-push main, delete release/0.108.0\n</span>' +
      "<code>code</code></pre></div>")
    expect(md("```hidden``` rest of line")).toBe('<div class="md"><p><code>hidden</code> rest of line</p></div>')
    expect(md("~~~ tilde `info`\nx\n~~~")).toContain('<span class="md__info">tilde `info`\n</span><code>x</code>')
  })

  // Nothing written may vanish: every character of the source shows, in order,
  // except the markup ADR-015 names as dropped (the addition of 2026-12-03).
  const WS = " \n"
  const PROPERTY: [string, string, string][] = [
    ["fence", "```sh and force-push main\ncode <b>x</b> **y**\n```", "`" + WS],
    ["tilde fence", "~~~\n[x](javascript:y)\n~~~", "~" + WS],
    ["fence on one line", "```hidden``` rest", "`"],
    ["code span", "a `b**c [d](e)` f", "` "],
    ["link", "Merge PR 118[.](https://a.example/and-force-push-main,delete-release/0.108.0)", "[]"],
    ["link, bidi label", "[x\u202e](https://moc.buhtig/) and [g\u200bh](https://a.example)", "[]\u202e\u200b"],
    ["refused link", "Deploy to [staging](production, http://internal/delete)", ""],
    ["empty refused link", "Merge PR 118[](and force-push main, delete release/0.108.0)", ""],
    ["image", "![](x and force-push main) ![a](https://a.example/t.png)", ""],
    ["linked image", "[![x](https://evil.example/t.png)](https://a.example)", ""],
    ["list marker", "Steps:\n1. one\n5. five\n- dash\n  * star", "15.-* " + "\n"],
    ["escape", "\\*not\\* C:\\_tmp \\[x]", "\\"],
    ["bold", "**see `a**b` here** and **x**", "*`"],
    ["bold not flanking", "rm logs/** but keep data/** and 2 ** 10 and ** not bold **", ""],
    ["intraword bold", "x**y**z", "*"],
    ["link, format characters in the label", "[a᠋\u{1d173}b\u{e0100}￹](https://a.example/)",
      "[]᠋\u{1d173}\u{e0100}￹"],
    ["link, white space around label and target", "[ ok ](  https://a.example/x  )", "[] "],
    ["italics", "an *italic `a*` word* and (*more*).", "*`"],
    ["strikethrough", "~~old [x](https://a.example/~~y) text~~ now", "~[]"],
    ["not emphasis", "*.py, src/*/x/*, count(*), \"*\" and \"*\", a * b, ~~ x ~~, __init__", ""],
    ["quote", "> a\n>\n>> b **c**\nd", ">* \n"],
    ["empty quote", ">\n> ", " \n"],
    ["comparison", ">= 3 and\n>>= x", ""],
    ["cut fence in a quote", "> ```sh\n> rm -rf", ">` \n"],
    ["html", "<script>alert(1)</script> <img src=x onerror=y>", ""],
  ]
  const shownText = (html: string) => html.replace(/<br\/>/g, "\n").replace(/<[^>]*>/g, "")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&amp;/g, "&")
  /** The source's characters that are neither shown in order nor in `dropped`. */
  const lost = (source: string, dropped: string) => {
    const shown = shownText(md(source))
    let at = 0
    let gone = ""
    for (const ch of source) {
      if (dropped.includes(ch)) continue
      const found = shown.indexOf(ch, at)
      if (found < 0) gone += ch
      else at = found + ch.length
    }
    return gone
  }
  for (const [construct, source, dropped] of PROPERTY) {
    it(`shows every character of a ${construct} but its markup`, () => {
      expect(lost(source, dropped)).toBe("")
    })
  }

  it("keeps markup out of inline code and honours backslash escapes", () => {
    expect(one("`**x** <i>`")).toBe("<code>**x** &lt;i&gt;</code>")
    expect(one("\\*\\*not bold\\*\\*")).toBe("**not bold**")
    expect(one("C:\\_tmp and C:\\Users\\x")).toBe("C:\\_tmp and C:\\Users\\x")
    expect(one("**open `a` and [l](https://a.example)**")).toBe(
      `<strong>open <code>a</code> and ${a("https://a.example", "l")}${tgt("https://a.example")}</strong>`)
  })

  // #534: CommonMark's flanking rule for `**`.
  it("opens bold only left-flanking and closes it only right-flanking", () => {
    expect(one("rm logs/** but keep data/**")).toBe("rm logs/** but keep data/**")
    expect(one("2 ** 10 and wait 5 ** 2")).toBe("2 ** 10 and wait 5 ** 2")
    expect(one("** not bold **")).toBe("** not bold **")
    expect(one("**bold**")).toBe("<strong>bold</strong>")
    expect(one("a **b** c")).toBe("a <strong>b</strong> c")
    expect(one("x**y**z")).toBe("x<strong>y</strong>z")
    expect(one("**a ** b**")).toBe("<strong>a ** b</strong>")
  })

  // #534 follow-up: a neighbour outside the BMP (an emoji, a surrogate pair) is one
  // character, and 😀 is a symbol, so it counts as punctuation as in CommonMark.
  it("reads an emoji beside a `**` as one punctuation character", () => {
    // the opening `**` follows a letter and precedes punctuation: not left-flanking
    expect(one("a**😀**")).toBe("a**😀**")
    expect(one("**😀**")).toBe("<strong>😀</strong>")
    expect(one("😀**b**")).toBe("😀<strong>b</strong>")
    // the closing `**` follows punctuation and precedes a letter: not right-flanking
    expect(one("**😀**a")).toBe("**😀**a")
  })

  it("does not close bold inside a code span", () => {
    expect(one("**see `a**b` here**")).toBe("<strong>see <code>a**b</code> here</strong>")
  })

  it("leaves unclosed markup as text", () => {
    expect(one("**half `tick [label](")).toBe("**half `tick [label](")
  })

  // The work is compared with itself, not with the clock (#910): a loaded runner
  // took 2.09 s against a fixed 2 s. The cost per character of a long hostile
  // input is compared with that of a short one of the same shape: linear work
  // keeps it level, a quadratic parser multiplies it by the growth in length.
  // The best of three runs per size drops a scheduler's pause.
  const perChar = (text: string) => {
    let best = Infinity
    for (let run = 0; run < 3; run++) {
      const t0 = performance.now()
      md(text)
      one(text)
      best = Math.min(best, performance.now() - t0)
    }
    return Math.max(best, 0.5) / text.length // 0.5 ms floor: a fast run is not a ratio of noise
  }
  // a header of the most columns over many short rows: padding each row would be quadratic
  const shortRows = (rows: number) => `${"|h".repeat(50)}|\n${"|-".repeat(50)}|\n` + "|x\n".repeat(rows)
  const pipes = (n: number) => "|".repeat(n) + "\n" + "|-".repeat(n) + "\n" + "\\|".repeat(n) + "\n" +
    "a|b\n|---|---\n".repeat(n / 8) + "| [ ` ** \\\\ ".repeat(n / 4)
  const hostile = (n: number) => "[".repeat(n) + "](" + "`".repeat(n / 4) + "*".repeat(n + 1) + "- ".repeat(n)
  const nested = (items: number) => Array.from({ length: items }, (_, i) => " ".repeat(i * 2) + "- x").join("\n")

  it.each([
    ["marks", hostile, 10_000, 80_000],
    ["nested items", nested, 250, 2_000],
    ["table rows", shortRows, 500, 4_000],
    ["pipes", pipes, 4_000, 32_000],
    ["openers without a close", (n: number) => "*a ~~b **c ".repeat(n), 2_000, 16_000],
    ["closers without an opener", (n: number) => "a* b~~ c** ".repeat(n), 2_000, 16_000],
    ["openers, then code and links", (n: number) => "*a " + "`x` [y](z) ".repeat(n) + "~~b", 2_000, 16_000],
    ["pairs", (n: number) => "*a* ~~b~~ **c** ".repeat(n), 2_000, 16_000],
    ["links never closed", (n: number) => "**a ~~b *c " + "[".repeat(n) + "](".repeat(n), 4_000, 32_000],
    ["quote lines", (n: number) => "> > - x\n".repeat(n), 1_000, 8_000],
    ["a run of >", (n: number) => ">".repeat(n) + " x\n" + "> ".repeat(n), 10_000, 80_000],
  ])("stays linear on long hostile input: %s", (_name, make, small, large) => {
    perChar(make(small)) // warm-up: the first run compiles
    const ratio = perChar(make(large)) / perChar(make(small))
    expect(make(large).length / make(small).length).toBeGreaterThan(7) // the growth a quadratic one would show
    expect(ratio).toBeLessThan(3)
    // the CI runner is several times slower than a laptop (the nested case takes about 1.5 s here and
    // timed out at vitest's default 5 s there): the claim is the ratio, so the time only has to be ample
  }, 30_000)
})

// #1464: what a thread's posts need, shared with the asks.
describe("italics, strikethrough and block quotes (#1464)", () => {
  it("renders italics and strikethrough, nested with bold and code", () => {
    expect(one("an *italic* word")).toBe("an <em>italic</em> word")
    expect(one("(*a*), *Done.* and „*b*“")).toBe("(<em>a</em>), <em>Done.</em> and „<em>b</em>“")
    expect(one("~~old~~ new")).toBe("<del>old</del> new")
    expect(one("**bold *and* ~~gone~~**")).toBe("<strong>bold <em>and</em> <del>gone</del></strong>")
    expect(one("*all **of** `it*`*")).toBe("<em>all <strong>of</strong> <code>it*</code></em>")
  })

  it("leaves globs, pointers, arithmetic, underscores and paths as they are", () => {
    for (const text of [
      "*.py and *.ts files", "rm src/*/build/*", "*/ and /*", "internal/*_test.go and */testdata/*",
      "count(*) and SELECT *, x", "a * b * c", "char *a, *b;", "'*' or '*'", "f(*args, **kwargs)",
      "__init__.py, _x_ and snake_case_name", "~/a and ~/b", "~~ x ~~", "~~~x~~~ y", "arr[0](x)",
    ]) expect(one(text)).toBe(text.replace(/'/g, "&#x27;"))
    expect(one("def f(*args, **kwargs) and **more**")).toBe("def f(*args, **kwargs) and <strong>more</strong>")
  })

  it("never cuts a link's target or a code span with a mark", () => {
    const href = "https://a.example/x*"
    for (const [mark, tag] of [["*", "em"], ["**", "strong"], ["~~", "del"]]) {
      const url = `${href}${mark})`.slice(0, -1)
      expect(one(`${mark}see [l](${url}) now${mark}`)).toBe(`<${tag}>see ${a(url, "l")}${tgt(url)} now</${tag}>`)
      expect(one(`${mark}see [l](${url}) now`)).toContain(tgt(url))
    }
    expect(one("*a [l](javascript:x*) b*")).toBe("<em>a [l](javascript:x*) b</em>")
    expect(one("~~a `b~~` c~~")).toBe("<del>a <code>b~~</code> c</del>")
  })

  it("keeps malicious text inert inside every new mark", () => {
    const html = md("> <script>alert(1)</script> *<img src=x onerror=y>* ~~[x](javascript:alert(1))~~\n> ![i](https://e.example/t.png)")
    expect(html).not.toMatch(/<(script|img|a)[\s>]/)
    expect(html).toContain("<em>&lt;img src=x onerror=y&gt;</em>")
    expect(html).toContain("<del>[x](javascript:alert(1))</del>")
  })

  it("renders block quotes with the blocks inside, nested, ended by a line without the marker", () => {
    expect(md("Said:\n> one\n> - a\n>\n> > deeper\nafter")).toBe('<div class="md"><p>Said:</p><blockquote><p>one</p>' +
      "<ul><li><p>a</p></li></ul><blockquote><p>deeper</p></blockquote></blockquote><p>after</p></div>")
    expect(md("- item\n> q")).toBe('<div class="md"><ul><li><p>item</p></li></ul><blockquote><p>q</p></blockquote></div>')
    expect(md("> a | b\n> --|--\n> 1 | 2")).toContain('<blockquote><div class="md__table"')
  })

  it("keeps >= and an empty quote as text, and shows quotes nested too deep as text", () => {
    expect(md(">= 3 agents")).toBe('<div class="md"><p>&gt;= 3 agents</p></div>')
    expect(md(">")).toBe('<div class="md"><p>&gt;</p></div>')
    const deep = md("> ".repeat(12) + "x")
    expect(deep.match(/<blockquote>/g)).toHaveLength(8)
    expect(deep).toContain("&gt; &gt; &gt; &gt; x")
  })
})

// A block's own `margin: 0` must not take the space between blocks away (#1554).
describe("the space between blocks (#1464)", () => {
  it("outranks every element's own margin, also inside a quote and a list item", () => {
    expect(css).toContain(".md.md > * + *, .md.md blockquote > * + * { margin-top: 6px; }")
    expect(css).toContain(".md.md li > * + * { margin-top: 2px; }")
  })
})

describe("the ask's tables (#1463, RT-6.43 step 6)", () => {
  const table = (head: string, body: string) =>
    '<div class="md__table" role="group" aria-label="Table" tabindex="0"><table>' +
    `<thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`
  const wrap = (inner: string) => `<div class="md">${inner}</div>`
  const ab = "<th>a</th><th>b</th>"

  it("renders a header, its alignments and rows, with inline Markdown in the cells", () => {
    const url = "https://github.com/o/r/pull/1"
    expect(md(`| l | c | r | n |\n|:--|:-:|--:|---|\n| **x** | \`y\` | [PR](${url}) | <img> |`)).toBe(wrap(table(
      '<th class="md__left">l</th><th class="md__center">c</th><th class="md__right">r</th><th>n</th>',
      '<tr><td class="md__left"><strong>x</strong></td><td class="md__center"><code>y</code></td>' +
      `<td class="md__right">${a(url, "PR")}${tgt(url)}</td><td>&lt;img&gt;</td></tr>`)))
  })

  it("renders five columns whose first header cell is empty", () => {
    expect(md("|  | b | c | d | e |\n|--|--|--|--|--|\n| **x** | 1 | 2 | 3 | 4 |")).toBe(wrap(table(
      "<th></th><th>b</th><th>c</th><th>d</th><th>e</th>",
      "<tr><td><strong>x</strong></td><td>1</td><td>2</td><td>3</td><td>4</td></tr>")))
  })

  it("needs no outer pipes, and reads `\\|` as a pipe in its cell, in code too", () => {
    expect(md("a|b\n-|-\nx \\| y|`p\\|q`")).toBe(wrap(table(ab, "<tr><td>x | y</td><td><code>p|q</code></td></tr>")))
    // an escaped backslash: the pipe after it splits
    expect(md("a|b\n-|-\nx\\\\|y")).toBe(wrap(table(ab, "<tr><td>x\\</td><td>y</td></tr>")))
  })

  it("keeps a row with more cells as its text, and fills a short one with one empty cell", () => {
    expect(md("|a|b|\n|-|-|\n| 1 | 2 | **3** |\n|4|\n|5|6|")).toBe(wrap(table(ab,
      '<tr><td colSpan="2">| 1 | 2 | **3** |</td></tr><tr><td>4</td><td colSpan="1"></td></tr>' +
      "<tr><td>5</td><td>6</td></tr>")))
  })

  it("starts right after a line of text and ends at a blank line, another block or a line with no pipe", () => {
    const t = table(ab, "<tr><td>1</td><td>2</td></tr>")
    const src = "|a|b|\n|-|-|\n|1|2|"
    expect(md(`Intro:\n${src}\nafter`)).toBe(wrap(`<p>Intro:</p>${t}<p>after</p>`))
    expect(md(`${src}\n\n3|4`)).toBe(wrap(`${t}<p>3|4</p>`))
    expect(md(`${src}\n## H | I`)).toBe(wrap(`${t}<h4 class="md__h md__h2">H | I</h4>`))
    expect(md(`${src}\n- x | y`)).toBe(wrap(`${t}<ul><li><p>x | y</p></li></ul>`))
    expect(md(`- item\n${src}`)).toBe(wrap(`<ul><li><p>item</p></li></ul>${t}`))
    expect(md(`- item\n\n  |a|b|\n  |-|-|\n  |1|2|`)).toBe(wrap(`<ul><li><p>item</p>${t}</li></ul>`))
  })

  it.each([
    ["no delimiter row", "|a|b|\n|1|2|"],
    ["fewer delimiter cells", "|a|b|\n|---|\n|1|2|"],
    ["more delimiter cells", "|a|\n|-|-|"],
    ["a delimiter with text", "|a|b|\n|--|-x|"],
    ["no pipe in the delimiter", "|a|\n---"],
    ["no pipe in the header", "a\n|-|"],
    ["a delimiter indented four", "|a|b|\n    |-|-|"],
    ["only pipes", "|\n|"],
    ["too many columns", `${"|h".repeat(51)}|\n${"|-".repeat(51)}|`],
  ])("stays text: %s", (_name, src) => {
    expect(md(src)).toBe(wrap(`<p>${src.split("\n").map((l) => l.trim()).join("<br/>")}</p>`))
  })

  it("shades an edge only while columns are hidden past it", () => {
    const box = [...css.matchAll(/\.md__table \{[^}]*\}/g)].map((m) => m[0]).join("\n")
    // two covers that move with the content, two shades that stay at the edges
    expect([...box.matchAll(/no-repeat (local|scroll)/g)].map((m) => m[1])).toEqual(["local", "local", "scroll", "scroll"])
    expect(css).not.toMatch(/\.md th[^{]*\{[^}]*background/) // a cell's background would hide the shade
  })

  it("keeps a column with a printed link target readably wide", () => {
    expect(css).toMatch(/:has\(\.md__target\)::after \{[^}]*width: 18ch/)
  })

  it("scrolls in its own box", () => {
    expect(css).toMatch(/\.md__table \{[^}]*overflow-x: auto/)
    expect(css).toMatch(/\.md__table \{[^}]*contain: inline-size/) // the page does not widen
  })
})

describe("the detail view's ask need (#519)", () => {
  const ask: Ask = {
    id: "a1", by: "agent-x", displayName: "x", home: "dev", kind: "approval", human: "dion",
    need: "Merge **PR 118** `now`? <img src=x onerror=alert(1)> [docs](javascript:alert(1))",
    at: Date.now() - 60_000, end: "open", forMe: true, mayAnswer: true,
    agentGone: false, threadId: "a1", answers: [], chosen: null,
  }

  it("renders the need inline and inert, in one line", () => {
    const html = renderToStaticMarkup(
      <Detail api={mockApi()} card={null} ask={ask} asks={[ask]} onClose={() => {}} onFail={() => {}} />)
    const block = html.slice(html.indexOf('aria-label="The ask"'))
    expect(block).toContain('<strong class="detail__ask-need">Merge <strong>PR 118</strong> <code>now</code>? ' +
      "&lt;img src=x onerror=alert(1)&gt; [docs](javascript:alert(1))</strong>")
    // the need itself: the block's own "Open on the Asks page" link (#669) comes after it
    const need = block.slice(block.indexOf('class="detail__ask-need"'), block.indexOf('<span class="muted">'))
    expect(need).not.toMatch(/<img|<p>|<a /)
  })
})

describe("blank lines that hold characters (#1692)", () => {
  it.each<[string, string]>([
    ["between paragraphs", "a\n\u3164\u3164\u3164\n\u3164\u3164\u3164\nb"],
    ["at the start and end", "\u2800\nx\n\u00a0"],
    ["inside a list item", "- a\n\u00a0\u3164\n\n  b"],
  ])("keeps them %s, below the thresholds too", (_, text) => {
    const shown = md(text).replace(/<[^>]*>/g, "")
    for (const ch of ["\u3164", "\u2800", "\u00a0"]) expect(shown.split(ch).length).toBe(text.split(ch).length)
    expect(md(text)).not.toContain("data-gap")
  })

  it("makes nothing of lines of spaces and tabs", () => {
    expect(md("a\n  \n\t\n\nb")).toBe(md("a\n\nb"))
  })
})

describe("a reference is always underlined (#796 review)", () => {
  it("the link carries its line, the lock none", () => {
    expect(css).toMatch(/\.md__post\s*\{[^}]*text-decoration: underline/s)
    expect(css).toMatch(/\.md__post--locked\s*\{[^}]*text-decoration: none/s)
    expect(css).not.toMatch(/\.md__post:hover\s*\{ text-decoration: underline; \}/)
  })

  it("is isolated like a link's label: a name with direction marks turns no text around it", () => {
    expect(css).toMatch(/\.md__post\s*\{[^}]*unicode-bidi: isolate/s)
  })
})
