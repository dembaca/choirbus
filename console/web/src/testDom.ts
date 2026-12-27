// Test helper: the elements of a page part as React writes them (renderToStaticMarkup), so that a test reads what
// a person sees and not a string of markup. React writes every element closed and every text escaped; anything
// else here is an error.

export interface El { tag: string; attrs: Record<string, string>; children: (El | string)[] }

const VOID = ["br", "input", "img", "hr"]
const ENTITIES: Record<string, string> = { "&lt;": "<", "&gt;": ">", "&quot;": "\"", "&#x27;": "'", "&amp;": "&" }
const unescape = (text: string): string => text.replace(/&(?:lt|gt|quot|amp|#x27);/g, (e) => ENTITIES[e])

const attrsOf = (text: string): Record<string, string> =>
  Object.fromEntries([...text.matchAll(/([\w-]+)="([^"]*)"/g)].map((m) => [m[1], unescape(m[2])]))

export function dom(html: string): El {
  const root: El = { tag: "", attrs: {}, children: [] }
  const open = [root]
  for (const [part, close, tag, attrs] of html.replaceAll("<!-- -->", "").matchAll(/<(\/?)([a-z][a-z0-9]*)([^>]*)>|[^<]+/g)) {
    const at = open[open.length - 1]
    if (tag === undefined) at.children.push(unescape(part))
    else if (close) {
      if (at.tag !== tag) throw new Error(`</${tag}> closes <${at.tag}>`)
      open.pop()
    } else {
      const el: El = { tag, attrs: attrsOf(attrs), children: [] }
      at.children.push(el)
      if (!VOID.includes(tag)) open.push(el)
    }
  }
  if (open.length !== 1) throw new Error(`<${open[open.length - 1].tag}> stays open`)
  return root
}

export const has = (el: El, cls: string): boolean => (el.attrs.class ?? "").split(" ").includes(cls)
export const elements = (el: El): El[] => el.children.filter((c): c is El => typeof c !== "string")

/** Every element below that has the class or is of the tag, in the page's order. */
export function all(el: El, what: string): El[] {
  return elements(el).flatMap((c) => [...(has(c, what) || c.tag === what ? [c] : []), ...all(c, what)])
}

export const textOf = (el: El): string => el.children.map((c) => (typeof c === "string" ? c : textOf(c))).join("")

/** The text a <bdo> of Drawn.tsx stands for, by what it shows: a number as its character, a count as its spaces. */
export function readText(bdo: El): string {
  if (bdo.tag !== "bdo" || bdo.attrs.dir !== "ltr") throw new Error("no drawn text")
  return bdo.children.map((c) => (typeof c === "string" ? c : readPiece(c))).join("")
}

function readPiece(el: El): string {
  if (el.tag === "br" || has(el, "wrap-start")) return ""
  if (has(el, "wrap-word")) return el.children.map((c) => (typeof c === "string" ? c : readPiece(c))).join("")
  const shown = textOf(el)
  if (has(el, "drawn__code")) return String.fromCodePoint(parseInt(/^U\+([0-9A-F]{4,6})$/.exec(shown)![1], 16))
  if (has(el, "drawn__spaces")) return " ".repeat(Number(/^(\d+) spaces?$/.exec(shown)![1]))
  if (!has(el, "drawn__far")) throw new Error(`an unknown mark ${el.attrs.class}`)
  return shown
}
