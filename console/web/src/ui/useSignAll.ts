import { useEffect, useRef, useState } from "react"
import type { Operator } from "../api/types"
import { firstKeyCame } from "../trust/unsigned"
import { FRESH_NOTES, loginOld, otherPerson, said, thenFresh } from "./freshLogin"
import { dueItems, storedItems, type Page, type SignAllIn } from "./signAllRows"
import { signRows, startOf, type SignItem, type SignRun } from "./signRun"
import type { Note } from "./useApprovals"
import { useLeft } from "./useLeft"

/** What a row's gesture works with: the page as rendered last, with `by`, the person the dialog signs as and their
 * newest login. A gesture never goes on for another person than the dialog was opened by. */
function useReading(i: SignAllIn) {
  const latest = useRef(i)
  latest.current = i
  const by = useRef(i.me)
  const tried = useRef<Page["tried"]>(new Map())
  const left = useLeft()
  const isOther = (): boolean => left() || otherPerson(by.current, latest.current.me)
  const read = (): Page => {
    if (isOther()) throw new Error(FRESH_NOTES.other)
    return { ...latest.current, me: by.current, tried: tried.current }
  }
  /** The row as storage holds its setting now; on another person's page as it is: its gesture, or what is
   * asked before the sending, says why not. */
  const now = (item: SignItem): SignItem | null =>
    isOther() ? item : storedItems(read).find((x) => x.id === item.id) ?? null
  /** The rows of a dialog opened now, by the page's person. */
  const list = (): SignItem[] => {
    by.current = latest.current.me
    tried.current = new Map()
    return storedItems(read)
  }
  return { by, now, list }
}

/** The dialog over the settings without a signature: it opens right after the first passkey was added and at the
 * box's "Sign", never by itself on a later visit. */
export function useSignAll(i: SignAllIn) {
  const [run, setRun] = useState<SignRun | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const { by, now, list } = useReading(i)
  const due = dueItems(i, i.foreign.now).length
  const opened = useRef(0) // counts the openings: a gesture or a pop-up that ends after "Later" shows nothing
  const working = useRef(false) // `busy` before the page is drawn again: a second click starts nothing
  const begin = (next: SignRun | null): void => { opened.current += 1; setNote(null); setRun(next) }
  const open = (): void => {
    const items = due > 0 ? list() : []
    if (items.length > 0) begin(startOf(items))
  }
  const was = useRef(i.keys)
  useEffect(() => {
    if (firstKeyCame(was.current, i.keys)) open()
    was.current = i.keys
  }, [i.keys])
  const later = (): void => { begin(null) }

  /** The click: the open rows, after a fresh login in a pop-up where the login is too old (RT-6.52 step 1b). */
  const go = (from: SignRun): Promise<boolean> => {
    const mine = opened.current
    const isOpen = (): boolean => opened.current === mine
    const rows = async (me: Operator, byClick: boolean): Promise<boolean> => {
      if (!isOpen()) return false // "Later" while the pop-up was open
      by.current = me
      setBusy(true)
      const show = (next: SignRun): boolean => {
        if (isOpen()) setRun(next.rows.length > 0 ? next : null) // every row left the list: nothing to say
        return isOpen()
      }
      await signRows(from, show, { byClick, now })
      return true
    }
    const old = loginOld(i.me)
    if (!old && !from.stale) return rows(i.me, true)
    const say = (n: Note | null): void => { if (isOpen()) setNote(n) }
    // `force`: the server refused a login that the page held fresh
    return thenFresh({ ...i, force: !old }, { setBusy, setNote: say }, (me) => rows(me, false))
  }
  const sign = (): void => {
    if (run === null || working.current) return
    if (otherPerson(by.current, i.me)) { setNote(said("other")); return }
    working.current = true
    setNote(null)
    void go(run).finally(() => { working.current = false; setBusy(false) })
  }
  return { due, run, busy, note, open, act: { sign, later } }
}

export type SignAll = ReturnType<typeof useSignAll>
