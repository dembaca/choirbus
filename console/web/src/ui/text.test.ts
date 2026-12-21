import { describe, expect, it } from "vitest"
import { cap } from "./text"

describe("cap (#1268)", () => {
  it("raises the first letter and leaves the rest as it is", () => {
    expect(cap("tokens (raw)")).toBe("Tokens (raw)")
    expect(cap("Tokens")).toBe("Tokens")
    expect(cap("pH value")).toBe("PH value")
  })
  it("leaves an empty text, a digit and an emoji in front alone", () => {
    expect(cap("")).toBe("")
    expect(cap("1-5 min")).toBe("1-5 min")
    expect(cap("👍 yes")).toBe("👍 yes")
  })
})
