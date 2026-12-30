/** A remark's text as the server publishes it (RT-6.43 step 14, ADR-031; `remarks.clean`): every
 * line break as \n, a tab as a space, and without control, zero-width and direction characters,
 * which the asking agent's host refuses. */
// eslint-disable-next-line no-control-regex
const HIDDEN = /[\x00-\x09\x0b-\x1f\x7f-\x9f\xad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\ufff9-\ufffb\p{Cs}\u{e0000}-\u{e007f}]/gu

export function cleanRemark(text: string): string {
  return text.replace(/\r\n?|[\u2028\u2029]/g, "\n").replace(/\t/g, " ").replace(HIDDEN, "")
}

/** The most bytes a remark's text has in UTF-8 (natsbus.REMARK_TEXT_MAX). */
export const REMARK_MAX_BYTES = 3000
/** From this many bytes left on, the counter shows. */
export const REMARK_NEAR = 300

export const remarkBytes = (text: string): number => new TextEncoder().encode(cleanRemark(text)).length
