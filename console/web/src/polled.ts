// Effects that run only while something holds, and reads that repeat.
import { useEffect } from "react"

/** `effect` only while `on`: the operators' reads start once `/v1/me` says so. */
export function useWhile(on: boolean, effect: () => void | (() => void), deps: readonly unknown[]): void {
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => (on ? effect() : undefined), [on, ...deps])
}

/** `load` now and every `ms` while `on`; at once again when `ms` changes. */
export function usePolled(on: boolean, load: () => unknown, ms: number): void {
  useWhile(on, () => {
    void load()
    const timer = setInterval(load, ms)
    return () => { clearInterval(timer) }
  }, [load, ms])
}
