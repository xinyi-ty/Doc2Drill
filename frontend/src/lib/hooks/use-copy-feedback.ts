import { useCallback, useEffect, useRef, useState } from 'react'

export function useCopyFeedback(timeoutMs = 1500) {
  const [copied, setCopied] = useState(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current)
      }
    }
  }, [])

  const copy = useCallback(
    async (text: string) => {
      try {
        await navigator.clipboard.writeText(text)
        setCopied(true)
        if (timerRef.current !== null) {
          clearTimeout(timerRef.current)
        }
        timerRef.current = setTimeout(() => {
          setCopied(false)
          timerRef.current = null
        }, timeoutMs)
      } catch {
        // Ignore clipboard failure in restricted contexts.
      }
    },
    [timeoutMs]
  )

  return { copied, copy }
}
