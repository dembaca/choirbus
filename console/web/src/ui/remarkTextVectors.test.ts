import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { cleanRemark, remarkBytes, REMARK_MAX_BYTES } from "./remarkText"

/* The text of a remark, cleaned as both sides of the console clean it (RT-6.43 step 14):
 * the page's `cleanRemark` and the server's `remarks.clean` share one vector
 * (tests/vectors/remark-text.json, read too by console/server/tests/test_remark_text_vectors.py), so
 * a rule that drifts on one side alone is seen. */
type Row = { name: string; input: string; text: string; bytes: number; fits: boolean }
const rows = (JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/remark-text.json", import.meta.url)), "utf8")) as { rows: Row[] }).rows

describe("a remark's text, cleaned as the server cleans it (shared vector)", () => {
  it.each(rows)("cleans and counts: $name", ({ input, text, bytes }) => {
    expect(cleanRemark(input)).toBe(text)
    expect(remarkBytes(input)).toBe(bytes)
    // the server cleans the page's text again: a second cleaning is a no-op
    expect(cleanRemark(text)).toBe(text)
  })

  it.each(rows)("reads the size limit as the server does: $name", ({ bytes, fits }) => {
    expect(bytes <= REMARK_MAX_BYTES).toBe(fits)
  })
})
