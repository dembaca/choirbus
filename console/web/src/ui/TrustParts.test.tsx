import { describe, expect, it } from "vitest"
import { TrustRefused } from "../api/types"
import { failureText } from "./TrustParts"

describe("failureText", () => {
  it("says what to do at the send limit (RT-6.52 step 10c, #1602)", () => {
    expect(failureText(new TrustRefused("rate", 429))).toBe("Too many at once. Send again in a minute.")
    expect(failureText(new TrustRefused("owner", 403))).toBe("Only the home's owner can change this.")
  })
})
