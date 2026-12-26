// How the console says that a signed setting or a mandate ends soon (#1493): the date turns amber in its last days.

/** In its last 7 days an end stands out. */
export const SOON_SEC = 7 * 86400

export const endsSoon = (until: number | null, now: number): boolean => until !== null && until > now && until - now <= SOON_SEC

/** "29 Dec", of a Unix time in seconds; the host writes the same form in its line at an ask (waiver.py). */
export const shortDay = (sec: number, timeZone?: string): string =>
  new Date(sec * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone })
