// What the page holds of the texts a person writes to an asking agent (RT-6.43 step 14): per person and ask, so
// the card and the panel behind "Chat with agent" show one text, and it is there again when either is opened
// anew. Per api object, so one page load has one memory; nothing is stored beyond the page.
import { useSyncExternalStore } from "react"
import type { Ask, ConsoleApi } from "../api/types"

/** Why a remark did not go out: the line under the field, a way to a fresh login where one
 * helps, and whether the ask takes no further text. */
export interface RemarkFailure { text: string; login: string | null; closed?: boolean }

export interface SentText { at: number; text: string }

export interface Written {
  text: string
  busy: boolean
  failed: RemarkFailure | null
  sent: readonly SentText[]
}

/** One person's text on one ask. */
export interface Pad { now: () => Written; set: (patch: Partial<Written>) => void }

interface Book { pads: Map<string, Written>; drawn: Set<() => void>; listen: (draw: () => void) => () => void }

const NOTHING: Written = { text: "", busy: false, failed: null, sent: [] }
const books = new WeakMap<ConsoleApi, Book>()

function newBook(): Book {
  const drawn = new Set<() => void>()
  return { pads: new Map(), drawn, listen: (draw) => { drawn.add(draw); return () => { drawn.delete(draw) } } }
}

function bookOf(api: ConsoleApi): Book {
  const book = books.get(api) ?? newBook()
  books.set(api, book)
  return book
}

/** The text of `who` on `ask`, drawn again on every change, wherever it was made. */
export function useWritten(api: ConsoleApi, ask: Pick<Ask, "by" | "id">, who: string | null): [Written, Pad] {
  const book = bookOf(api)
  const key = JSON.stringify([who, ask.by, ask.id])
  const now = () => book.pads.get(key) ?? NOTHING
  const set = (patch: Partial<Written>) => {
    book.pads.set(key, { ...now(), ...patch })
    for (const draw of [...book.drawn]) draw()
  }
  return [useSyncExternalStore(book.listen, now, now), { now, set }]
}
