// What one gesture of the box signs, home by home (#1801): each setting of its record with the value before and
// after, and for foreign requests the persons approved there or lost.
import type { HomeName, Marked } from "./foreignState"

/** A record's settings: the default and the homes with a level of their own. */
export interface Levels<L extends string> { def: L; own: Partial<Record<string, L>> }

/** One line: a home, or with `home` null the default's. `was` null: the value stays. */
export interface SignedLine { home: HomeName | null; was: string | null; value: string; people: Marked[] }

export interface Signed<L extends string> {
  before: Levels<L>; after: Levels<L>
  /** The page's homes, for the order. */
  homes: readonly HomeName[]
  /** How a level of a home (null: the default) is named. */
  name: (level: L, home: HomeName | null) => string
  /** Whether this browser knows the record before: else its values read "—". */
  known: boolean
  people?: ReadonlyMap<HomeName, Marked[]>
}

function valueIn<L extends string>({ def, own }: Levels<L>, home: HomeName | null, name: Signed<L>["name"]): string {
  if (home === null) return name(def, null)
  const level = own[home]
  return level === undefined ? `Default (${name(def, home)})` : name(level, home)
}

/** Every home the record names, before or after, in the page's order, then the default: never empty. */
export function signedLines<L extends string>({ before, after, homes, name, known, people = new Map() }: Signed<L>): SignedLine[] {
  const named = new Set([...Object.keys(before.own), ...Object.keys(after.own), ...people.keys()])
  const ordered = [...new Set([...homes, ...named])].filter((h) => named.has(h))
  return [...ordered, null].map((home) => {
    const value = valueIn(after, home, name)
    const was = known ? valueIn(before, home, name) : "—"
    return { home, was: was === value ? null : was, value, people: (home === null ? undefined : people.get(home)) ?? [] }
  })
}
