import { readdirSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"

// The software authenticator is for tests only (#1117): no file of the app imports it, so it never reaches
// the bundle next to the real passkey code (`passkey.ts`).
const SRC = fileURLToPath(new URL("..", import.meta.url))

/** Every file under src/, by its path relative to src/ (a name `readdirSync` cannot list is a file). */
function files(dir: string): string[] {
  return readdirSync(SRC + dir).flatMap((name) => {
    const rel = dir === "" ? name : `${dir}/${name}`
    try {
      return files(rel)
    } catch {
      return [rel]
    }
  })
}

const isTest = (f: string): boolean => /\.test\.tsx?$/.test(f)

describe("RT-6.55 the software authenticator stays out of the app (#1117)", () => {
  it("only test files import softPasskey", () => {
    const sources = files("").filter((f) => /\.(ts|tsx)$/.test(f) && f !== "trust/softPasskey.ts")
    expect(sources.length).toBeGreaterThan(50) // the walk found the app
    const importers = sources.filter((f) => /(from|import)\s*\(?\s*["'][^"']*softPasskey["']/.test(sourceText(f)))
    expect(importers.length).toBeGreaterThan(0) // keyVectors.test.ts does
    expect(importers.filter((f) => !isTest(f))).toEqual([])
  })
})
