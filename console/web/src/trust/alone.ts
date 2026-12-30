// One tab of this browser at a time judges, sends or removes what the person's passkeys signed (#1768).
/** How long a tab waits for another one. */
export const LOCK_MS = 20_000
export const BUSY_TEXT = "Another signature is still being sent. Try again."

/** The wait for another tab was too long: `job` never ran. */
export class Busy extends Error {
  constructor() { super(BUSY_TEXT) }
}

/** Runs `job` once no other tab runs one for the person. Never awaited before a gesture. Throws where the wait is too
 * long; without the browser's locks `job` runs at once. */
export async function alone<T>(anchor: string, job: () => Promise<T>): Promise<T> {
  const locks = (navigator as { locks?: LockManager }).locks
  if (locks === undefined) return job()
  const wait = new AbortController()
  const timer = setTimeout(() => { wait.abort() }, LOCK_MS)
  let began = false
  try {
    return await (locks.request(`cb.sign.${anchor}`, { signal: wait.signal }, () => { began = true; clearTimeout(timer); return job() }) as Promise<T>)
  } catch (e: unknown) {
    throw began ? e : new Busy()
  } finally { clearTimeout(timer) }
}
