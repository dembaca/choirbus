/** A label or title as the page shows it: sentence case, the first letter a capital. */
export const cap = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1)

/** A wait in the unit that reads best: seconds, minutes, or hours and minutes. */
export function wait(s: number | null): string {
  if (s === null) return "n/a"
  if (s < 60) return `${s} s`
  if (s < 3600) return `${Math.round(s / 60)} min`
  return `${Math.floor(s / 3600)} h ${String(Math.round((s % 3600) / 60)).padStart(2, "0")} min`
}
