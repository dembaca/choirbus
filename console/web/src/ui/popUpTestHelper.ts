// Test helper: the fresh login's pop-up without a browser. Not in hookTestHelper.ts, which stands in for "react" and
// so may load nothing that needs it. Nothing in the app imports it.
import { FRESH_MESSAGE } from "./freshLogin"

/** The page's `window` with a stand-in for the fresh login's pop-up (freshLogin.ts; `blocked`: the browser opens
 * none). `back`: its login returned. */
export function popUpWindow(blocked = false) {
  const origin = "https://console.example"
  const pop = { closed: false, close: () => { pop.closed = true } }
  const listeners = new Set<(e: unknown) => void>()
  let opened = 0
  return {
    pop,
    opened: () => opened,
    back: () => { for (const l of [...listeners]) l({ origin, source: pop, data: { type: FRESH_MESSAGE } }) },
    window: {
      open: () => { opened += 1; return blocked ? null : pop }, location: { origin },
      addEventListener: (type: string, l: (e: unknown) => void) => { if (type === "message") listeners.add(l) },
      removeEventListener: (_: string, l: (e: unknown) => void) => { listeners.delete(l) },
    },
  }
}
