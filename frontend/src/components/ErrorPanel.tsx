import { m } from 'motion/react'
import type { GameError } from '../game/reducer'
import { Icon } from './Icon'

interface Props {
  error: GameError
  inGame: boolean
  onRetry: () => void
  onQuit: () => void
  /** Leave a game that cannot go on and see its results. */
  onEnd: () => void
}

const TITLES: Partial<Record<GameError['failure']['code'], string>> = {
  network: 'Lost the signal',
  timeout: 'The server is snoozing',
  rate_limited: 'Slow down a beat',
  llm_unavailable: 'Lyric machine is busy',
  invalid_token: 'That round expired',
  bad_request: 'Something hit a wrong note',
}

export function ErrorPanel({ error, inGame, onRetry, onQuit, onEnd }: Props) {
  const gone = error.retry === null
  const title = gone ? 'This game was lost' : (TITLES[error.failure.code] ?? 'Something hit a wrong note')
  return (
    <m.div
      role="alert"
      initial={{ opacity: 0, scale: 0.95 }}
      animate={{ opacity: 1, scale: 1 }}
      className="card flex flex-col items-center gap-4 px-6 py-8 text-center"
    >
      <m.span
        animate={{ rotate: [0, -8, 8, -4, 0] }}
        transition={{ duration: 0.6, delay: 0.2 }}
        className="grid size-16 place-items-center rounded-full bg-coral/15 text-coral"
      >
        <Icon name="wifi" size={34} />
      </m.span>
      <div className="space-y-1">
        <h2 className="font-display text-2xl font-bold">{title}</h2>
        <p className="text-mist">
          {gone ? 'The server lost track of this game (it may have restarted).' : error.failure.message}
        </p>
        {inGame && (
          <p className="text-sm text-mist">
            {gone
              ? 'Rounds you played still count towards your stats.'
              : error.voided
                ? 'That round counts as a miss. We’ll deal you the next one.'
                : 'Your score and hearts are safe. The round clock keeps running, like the server’s.'}
          </p>
        )}
      </div>
      <div className="flex w-full flex-col gap-3 sm:flex-row sm:justify-center">
        {gone ? (
          inGame && (
            <button type="button" className="btn-chunk btn-sun" onClick={onEnd} autoFocus>
              <Icon name="arrow" /> See results
            </button>
          )
        ) : (
          <button type="button" className="btn-chunk btn-sun" onClick={onRetry} autoFocus>
            <Icon name="replay" /> {error.voided ? 'Next round' : 'Try again'}
          </button>
        )}
        <button type="button" className="btn-chunk btn-ghost" onClick={onQuit}>
          <Icon name="home" /> Home
        </button>
      </div>
    </m.div>
  )
}
