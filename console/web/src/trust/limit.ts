// A time limit for what the browser waits for: `fetch` has none of its own (#1768).
/** How long one send or removal may take: it holds the other tabs up (alone.ts). */
export const SEND_MS = 15_000
export const NO_ANSWER_TEXT = "No answer: it may have been sent."

/** No answer in time. What was asked for may still have happened, or happen yet. */
export class NoAnswer extends Error {}

/** `job`, or `NoAnswer` once it takes longer than `ms`. */
export function within<T>(ms: number, job: Promise<T>, text = NO_ANSWER_TEXT): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<never>((_, no) => { timer = setTimeout(() => { no(new NoAnswer(text)) }, ms) })
  return Promise.race([job, late]).finally(() => { clearTimeout(timer) })
}
