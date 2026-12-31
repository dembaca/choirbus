import { KeysRefused, type ConsoleApi, type KeysView } from "../api/types"
import { SEND_MS, within } from "../trust/limit"
import { KeysChanged, UNSIGNED, type SignerKey } from "../trust/unsigned"
import { pause } from "./rateWait"
import { CHANGED_TEXT } from "./standing"

/** The wait before the list is asked for again after a 429: the login service allows a person two requests a second. */
export const LIST_WAIT_MS = 1_000

/** The key list as it is now, asked for again after a 429; null where it cannot be read within `SEND_MS`, all waits
 * included. */
export async function listNow(api: Pick<ConsoleApi, "keysList">): Promise<KeysView | null> {
  const over = new AbortController()
  const read = async (): Promise<KeysView | null> => {
    for (;;) {
      try { return await api.keysList() } catch (e: unknown) {
        if (!(e instanceof KeysRefused) || e.status !== 429) return null
      }
      if (!await pause({ left: over.signal, freshUntil: undefined, say: () => {} }, Infinity, LIST_WAIT_MS)) return null
    }
  }
  return within(SEND_MS, read()).catch(() => null).finally(() => { over.abort() })
}

/** Only a passkey that is still on the list after the gesture signs a setting. Reads the key list between a gesture and
 * its sending, never before the gesture; throws where the passkey that signed is not on it, and where the list cannot be
 * read. `ends`: the signed record itself ends a follow or a mandate and grants nothing, so it goes out with a list that
 * cannot be read, not with one that lacks its passkey. `onKeys` takes the new list, where the caller does not take it
 * from the error. */
export async function stillListed(api: Pick<ConsoleApi, "keysList">, key: SignerKey, how: Listed = {}): Promise<void> {
  if (key === UNSIGNED) return
  listedIn(await listNow(api), key, how)
}

type Listed = { ends?: boolean; onKeys?: ((view: KeysView) => void) | undefined }

/** The same check on a list the caller read after the gesture (`listNow`), where that list serves another check too:
 * null, a list that could not be read. */
export function listedIn(view: KeysView | null, key: SignerKey, { ends = false, onKeys }: Listed = {}): void {
  if (key === UNSIGNED) return
  if (view === null) {
    if (ends) return
    throw new KeysChanged(null)
  }
  if (view.keys.some((k) => k.credential_id === key)) return
  onKeys?.(view)
  throw new KeysChanged(view, CHANGED_TEXT)
}
