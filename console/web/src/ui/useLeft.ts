import { useEffect, useRef } from "react"

/** Whether the page that holds the hook is gone: left, or another person's now (`Homes`). A passkey prompt or a pop-up
 * may still be open then, and what the page last knew says nothing any more. */
export function useLeft(): () => boolean {
  const left = useRef(false)
  useEffect(() => {
    left.current = false // StrictMode runs an effect twice
    return () => { left.current = true }
  }, [])
  return () => left.current
}
