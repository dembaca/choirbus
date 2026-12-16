import { describe, expect, it, vi } from "vitest"
import { endSessionKeys } from "./TopBar"

describe("RT-6.56 step 7 the logout ends the browser's session keys", () => {
  it("clears them, then sends the logout form", async () => {
    const submit = vi.fn()
    const clear = vi.fn(async () => {})
    const e = { preventDefault: vi.fn(), currentTarget: { submit } as unknown as HTMLFormElement }
    endSessionKeys(e, clear)
    expect(e.preventDefault).toHaveBeenCalled()
    await vi.waitFor(() => { expect(submit).toHaveBeenCalled() })
    expect(clear).toHaveBeenCalled()
  })

  it("logs out even when the store cannot be cleared", async () => {
    const submit = vi.fn()
    endSessionKeys({ preventDefault: () => {}, currentTarget: { submit } as unknown as HTMLFormElement },
      async () => { throw new Error("indexedDB") })
    await vi.waitFor(() => { expect(submit).toHaveBeenCalled() })
  })
})
