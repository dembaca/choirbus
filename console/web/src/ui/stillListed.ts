import type { ConsoleApi, KeysView } from "../api/types"
import { SEND_MS, within } from "../trust/limit"
import { KeysChanged, UNSIGNED, type SignerKey } from "../trust/unsigned"
import { CHANGED_TEXT } from "./standing"

/** Reads the key list between a gesture and its sending, never before the gesture; throws where the passkey that signed
 * is not on it any more: no host counts the record then. A list that cannot be read stops nothing, as the page signs
 * without one too (`followSignerOf`). `onKeys` takes the new list, where the caller does not take it from the error. */
export async function stillListed(api: Pick<ConsoleApi, "keysList">, key: SignerKey, onKeys?: (view: KeysView) => void): Promise<void> {
  if (key === UNSIGNED) return
  const view = await within(SEND_MS, api.keysList()).catch(() => null)
  if (view === null || view.keys.some((k) => k.credential_id === key)) return
  onKeys?.(view)
  throw new KeysChanged(view, CHANGED_TEXT)
}
