// Where the console keeps the session key (ADR-022 point 1): the non-extractable key pair itself in the
// browser's IndexedDB (a CryptoKey can be stored there and never read out), with its certificate and the
// time it runs out, per person. A script of this page can use the key while it lasts (the limit ADR-022
// names: at most 8 hours); logging out of the console ends it (TopBar, `clearAll`).
import type { Bytes } from "./signedobj"

export interface SessionRecord {
  pair: CryptoKeyPair; certificate: Bytes; exp: number; id: string
  homes?: string[]   // the homes the certificate names
  keys?: string[]    // the credential ids listed when it was certified: one of them gone, a new certificate
}

/** The store the page uses: the IndexedDB one in a browser, any other in a test. */
export interface SessionStore {
  load(anchor: string): Promise<SessionRecord | null>
  save(anchor: string, rec: SessionRecord): Promise<void>
  clear(anchor: string): Promise<void>
}

const DB = "choirbus-console"
const STORE = "session-keys"

const open = (): Promise<IDBDatabase> => new Promise((resolve, reject) => {
  const req = indexedDB.open(DB, 1)
  req.onupgradeneeded = () => { req.result.createObjectStore(STORE) }
  req.onsuccess = () => { resolve(req.result) }
  req.onerror = () => { reject(req.error ?? new Error("indexedDB")) }
})

const run = async <T>(mode: IDBTransactionMode, f: (s: IDBObjectStore) => IDBRequest<T>): Promise<T> => {
  const db = await open()
  try {
    return await new Promise<T>((resolve, reject) => {
      const req = f(db.transaction(STORE, mode).objectStore(STORE))
      req.onsuccess = () => { resolve(req.result) }
      req.onerror = () => { reject(req.error ?? new Error("indexedDB")) }
    })
  } finally { db.close() }
}

export const browserSessionStore: SessionStore = {
  async load(anchor) {
    const rec = await run("readonly", (s) => s.get(anchor) as IDBRequest<SessionRecord | undefined>)
    return rec ?? null
  },
  async save(anchor, rec) { await run("readwrite", (s) => s.put(rec, anchor)) },
  async clear(anchor) { await run("readwrite", (s) => s.delete(anchor)) },
}

/** Every session key this browser keeps, gone (the logout: a shared browser keeps none). */
export async function clearAll(): Promise<void> { await run("readwrite", (s) => s.clear()) }

/** The session key of `anchor` while it holds: stored, and `margin` seconds from running out at the most. A key
 * past that is dropped (the page asks for a new certificate: one gesture). */
export async function liveSession(store: SessionStore, anchor: string, now: number, margin = 60): Promise<SessionRecord | null> {
  const rec = await store.load(anchor)
  if (rec === null) return null
  if (rec.exp - margin <= now) { await store.clear(anchor); return null }
  return rec
}
