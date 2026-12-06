import { useEffect, useEffectEvent, useState } from 'react'

const TICK_MS = 100

/**
 * Deadline-based countdown (the round clock never pauses: the server measures from issue). Remaining time is always recomputed from
 * Date.now(), so throttled timers in background tabs cannot drift.
 * Calls `onExpire` once when the deadline passes and `onSecond` as each of
 * the final seconds begins.
 */
export function useCountdown(
  deadline: number | null,
  frozenMs: number,
  onExpire: () => void,
  onSecond?: (secondsLeft: number) => void,
): number {
  // `now` is only meaningful for the deadline it was measured against: until the effect has
  // ticked for a new deadline, fall back to `frozenMs` (no one-frame flash of a stale value).
  const [clock, setClock] = useState<{ now: number; deadline: number | null }>({ now: 0, deadline: null })
  const expire = useEffectEvent(onExpire)
  const second = useEffectEvent((s: number) => onSecond?.(s))

  useEffect(() => {
    if (deadline === null) return
    let lastSecond = Math.ceil((deadline - Date.now()) / 1000)
    let fired = false
    const tick = () => {
      const t = Date.now()
      setClock({ now: t, deadline })
      const left = deadline - t
      const s = Math.ceil(left / 1000)
      if (s !== lastSecond && s > 0) {
        lastSecond = s
        second(s)
      }
      if (left <= 0 && !fired) {
        fired = true
        expire()
      }
    }
    tick()
    const id = window.setInterval(tick, TICK_MS)
    const onVisible = () => document.visibilityState === 'visible' && tick()
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.clearInterval(id)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [deadline])

  if (deadline === null || clock.deadline !== deadline) return frozenMs
  return Math.max(0, deadline - clock.now)
}
