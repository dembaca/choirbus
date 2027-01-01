import logoUrl from "../assets/choirbus-logo.svg"

// The console's marks: the Choirbus logo — the website's own file
// (site/public/choirbus-logo.svg, copied to src/assets/), never redrawn —
// and the crown, sun and moon as drawn paths, no emoji. Each is decorative
// (aria-hidden or an empty alt) unless it carries its own label.

/** The logo beside the wordmark. Its navy tile melts into the dark page
 * (1.07:1): TopBar.css gives it a cream hairline there, as the site does. */
export function Logo({ size = 22 }: { size?: number }) {
  return <img className="logo" src={logoUrl} alt="" width={size} height={size} />
}

/** The coordinator's mark (the crown of its channel). */
export function CrownIcon({ size = 13, label, outline = false }: { size?: number; label?: string; outline?: boolean }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill={outline ? "none" : "currentColor"}
      stroke={outline ? "currentColor" : "none"} strokeWidth={outline ? 1.8 : 0}
      role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
      {label && <title>{label}</title>}
      <path d="M3 7l4.5 4L12 4l4.5 7L21 7l-2 12H5z" />
    </svg>
  )
}

/** The reviewer's eye: filled, or an outline for a role nobody holds. */
export function EyeIcon({ size = 13, outline = false }: { size?: number; outline?: boolean }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true"
      fill={outline ? "none" : "currentColor"} stroke="currentColor" strokeWidth={1.8}>
      <path d="M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z" />
      <circle cx="12" cy="12" r="3" fill={outline ? "none" : "var(--surface)"} />
    </svg>
  )
}

/** A guest's mark (an agent that visits a channel it does not call home): a doorframe with
 * an arrow going in from the left. */
export const GuestIcon = ({ size = 13, label }: { size?: number; label?: string }) =>
  <RowIcon size={size} label={label} d="M14 4h5a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-5M3 12h11M10 8l4 4-4 4" />

/** A person's mark (a `hu:` author in a thread, #796 review): a head and shoulders
 * beside the name, "person" for screen readers and no word shown — an agent that
 * calls itself the same never looks like her word (ADR-015 point 6). */
export const PersonIcon = ({ size = 12, label }: { size?: number; label?: string }) =>
  <RowIcon size={size} label={label}
    d="M12 4.5a3.5 3.5 0 1 1 0 7 3.5 3.5 0 0 1 0-7zM5 19.5a7 7 0 0 1 14 0" />

/** The lock of a post the reader may not open (#796): a closed padlock, no name. */
export const LockIcon = ({ size = 12, label }: { size?: number; label?: string }) =>
  <RowIcon size={size} label={label}
    d="M7 10V7a5 5 0 0 1 10 0v3M5.5 10h13a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1h-13a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1z" />

export function SunIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" aria-hidden="true">
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
    </svg>
  )
}

/** A mandate's last 24 h (#1264): an hourglass, a mark of its own (no other one means "ends soon").
 * Decorative: its wrapper carries the label. */
export function HourglassIcon({ size = 12 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M6 2h12M6 22h12M7 2v4l5 6-5 6v4M17 2v4l-5 6 5 6v4" />
    </svg>
  )
}

export function MoonIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a7 7 0 0 0 11 11z" />
    </svg>
  )
}

/** Three nodes and two lines: the mark of the graph strip (#353). Decorative:
 * its button carries the label. */
export function GraphIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" aria-hidden="true">
      <circle cx="5" cy="12" r="2.2" />
      <circle cx="18" cy="5" r="2.2" />
      <circle cx="18" cy="19" r="2.2" />
      <path d="M7 11 16 6M7 13l9 5" />
    </svg>
  )
}

export function SearchIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" aria-hidden="true">
      <circle cx="11" cy="11" r="7" />
      <path d="m20 20-3.5-3.5" />
    </svg>
  )
}

/** A speech bubble, hand-drawn: the mark of a thread. Labelled, so a button that
 * holds only a number still says what the number counts. */
export function SpeechBubbleIcon({ size = 14, label = "Thread" }: { size?: number; label?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" role="img" aria-label={label}>
      <path d="M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-8l-5 4v-4H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z" />
    </svg>
  )
}

/** A mark of one line: labelled, or decorative where its button carries the name and the tooltip. */
function RowIcon({ d, size = 16, label }: { d: string; size?: number; label?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"
      role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
      {label && <title>{label}</title>}
      <path d={d} />
    </svg>
  )
}
/** A bot's face with a plus: "Add agent". */
export const BotIcon = () => <RowIcon d="M5 9h9a2.5 2.5 0 0 1 2.5 2.5v6A2.5 2.5 0 0 1 14 20H5a2.5 2.5 0 0 1-2.5-2.5v-6A2.5 2.5 0 0 1 5 9zM9.5 3.3a1.2 1.2 0 1 1 0 2.4 1.2 1.2 0 0 1 0-2.4zM9.5 5.7V9M7 13.5v2M12 13.5v2M20 3.5v6M17 6.5h6" />
export const PencilIcon = () => <RowIcon d="M4 20l1-4L16.5 4.5l3 3L8 19l-4 1zM14.5 6.5l3 3" />
export const TrashIcon = () => <RowIcon d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 11v6M14 11v6" />
/** A passkey's badge. */
export const KeyIcon = ({ size = 14 }: { size?: number }) => <RowIcon size={size} d="M8 11a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM11 12l9-9M16 7l3 3" />
/** A badge's "Remove", and "Cancel". */
export const CrossIcon = () => <RowIcon size={12} d="M5 5l14 14M19 5L5 19" />
/** Something others get (the Manage page's "What others get"), and a setting that was signed. */
export const CheckIcon = ({ size = 14 }: { size?: number }) => <RowIcon size={size} d="M5 12.5l4.5 4.5L19 7.5" />
export const RenewIcon = () => <RowIcon size={14} d="M20 11a8 8 0 1 0-2.3 6.3M20 4v7h-7" />
/** A clock: not yet over, or (labelled) signed and not yet taken over everywhere. */
export const ClockIcon = ({ label }: { label?: string }) =>
  <RowIcon size={13} label={label} d="M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18zM12 7v5l3.5 2" />
/** A warning triangle. */
export const WarnIcon = ({ label }: { label?: string }) =>
  <RowIcon size={16} label={label} d="M12 4l9 16H3zM12 10v4.5M12 17.5v.5" />
/** "i" in a circle: more is in the tooltip. */
export const InfoIcon = () => <RowIcon size={14} d="M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18zM12 11v5.5M12 7.5v.5" />
/** An approval class: a pencil where it needs a signature, struck through where it does not. */
export const SignIcon = ({ signed }: { signed: boolean }) =>
  <RowIcon d={`M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16zM13.5 6.5l4 4${signed ? "" : "M3 3l18 18"}`} />

/** The coordinator of another home, in its row and under "Edit" alike. */
export const Crown = () => <span role="img" aria-label="Coordinator">👑</span>
