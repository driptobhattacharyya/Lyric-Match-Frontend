import { memo } from 'react'
import { remainingAt, type Round } from '../game/reducer'
import { useCountdown } from '../hooks/useCountdown'
import { buzz, sfx } from '../lib/sound'
import { RingTimer } from './RingTimer'

interface Props {
  round: Round | null
  fallbackMs: number
  onTimeUp: (roundId: number) => void
}

/**
 * Owns the 10 Hz countdown so only the ring re-renders on each tick, not the whole round.
 * The clock runs from when the round arrived until the round ends, through hints, checks and
 * errors alike: the server measures the same way (plus a 2 s grace).
 */
export const RoundClock = memo(function RoundClock({ round, fallbackMs, onTimeUp }: Props) {
  const open = round !== null && round.endedAt === null
  const remaining = useCountdown(
    open ? round.deadline : null,
    round ? (open ? round.durationMs : remainingAt(round, round.endedAt ?? 0)) : fallbackMs,
    () => {
      if (!round) return
      sfx.timeUp()
      buzz([80, 50, 80])
      onTimeUp(round.id)
    },
    (s) => {
      if (s <= 5) sfx.tick(s <= 3)
    },
  )
  return <RingTimer remainingMs={remaining} durationMs={round?.durationMs ?? fallbackMs} paused={!open} />
})
