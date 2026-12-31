// RT-6.55 step 5: the time limit of one request (#1768).
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { NO_ANSWER_TEXT, NoAnswer, within } from "./limit"

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

it("says that no answer came once the time is over, not before", async () => {
  const late = vi.fn()
  within(100, new Promise(() => {})).catch(late)
  await vi.advanceTimersByTimeAsync(99)
  expect(late).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1)
  expect(late.mock.calls).toEqual([[new NoAnswer(NO_ANSWER_TEXT)]])
})

it.each([["answered", () => Promise.resolve("yes"), "yes"], ["threw", () => Promise.reject(new Error("no")), "no"]])("leaves no timer behind once the job %s", async (_how, job, says) => {
  const got = within(100, job()).catch((e: Error) => e.message)
  expect(vi.getTimerCount()).toBe(1)
  expect(await got).toBe(says)
  expect(vi.getTimerCount()).toBe(0)
})
