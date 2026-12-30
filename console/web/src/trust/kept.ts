// The browser's storage for what the person signed. One that refuses to store (private mode, a full storage) keeps it
// in memory for the page's life, so a record just signed does not vanish at the next look.
const memory = new Map<string, string>()

/** What was kept last under `key`, null for nothing; throws where the storage cannot be read. */
export const readKept = (key: string): string | null => memory.get(key) ?? localStorage.getItem(key)

export function writeKept(key: string, text: string): void {
  try {
    localStorage.setItem(key, text)
    memory.delete(key)
  } catch { memory.set(key, text) }
}
