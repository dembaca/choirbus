import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import { KeysRefused } from "../api/types"
import { keysFailure, YourKeys } from "./YourKeys"

describe("RT-6.55 Your keys", () => {
  it("renders the page with the form to make a first key and no list yet", () => {
    const html = renderToStaticMarkup(<YourKeys api={mockApi()} anchor="ann" />)
    expect(html).toContain("Your keys")
    expect(html).toContain("Make your first key")
    expect(html).toContain("Every agent of the bus can read the list")
  })

  it("says what each refusal of the login service means for the person", () => {
    expect(keysFailure(new KeysRefused(503, "x", ""))).toContain("relying party")
    expect(keysFailure(new KeysRefused(403, "x", ""))).toContain("Sign in again")
    expect(keysFailure(new KeysRefused(400, "the keys of this service are made for a", "relying-party"))).toContain("address the operator set")
    expect(keysFailure(new KeysRefused(409, "this credential was removed and is never taken in again", "removed"))).toContain("never taken in again")
  })

  it("the stand-in api keeps a list the page can add to and remove from", async () => {
    const api = mockApi()
    expect((await api.keysList()).keys).toEqual([])
    const added = await api.keysPut("AAAA")
    expect(added.keys).toHaveLength(1)
    const after = await api.keysRemove(added.keys[0]?.credential_id ?? "")
    expect(after.keys).toEqual([])
    expect(after.removed).toHaveLength(1)
  })
})
