import { m } from 'motion/react'
import type { ReactNode, Ref } from 'react'
import { RULES, pointsBreakdown } from '../game/rules'
import type { RoundResult } from '../game/types'
import { Icon } from './Icon'

interface Props {
  result: RoundResult
  gameOver: boolean
  /** Server hearts left after this round. */
  hearts: number
  /** Take focus when shown (not while a dialog is open). */
  autoFocus: boolean
  continueRef?: Ref<HTMLButtonElement>
  ref?: Ref<HTMLElement>
  onContinue: () => void
}

const PRAISE = ['Nailed it!', 'Spot on!', 'Big ears!', 'Encore!', 'You know it!', 'Smooth!', 'Bang on!', 'Hit single!']
const MISS: Record<Exclude<RoundResult['outcome'], 'correct'>, string> = {
  wrong: 'Not this time!',
  timeout: "Time's up!",
  skipped: 'Skipped',
  expired: 'Round lost',
}

/** Bottom sheet that reports the round and waits for the player to continue. */
export function FeedbackBanner({ result, gameOver, hearts, autoFocus, continueRef, ref, onContinue }: Props) {
  const ok = result.outcome === 'correct'
  const { answer } = result
  const title =
    result.outcome === 'correct'
      ? result.streak >= 3
        ? `${result.streak} in a row!`
        : PRAISE[result.index % PRAISE.length]
      : MISS[result.outcome]
  const cta = gameOver ? 'See results' : 'Continue'
  const details = answer ? [answer.film ? `Film: ${answer.film}` : null, answer.year ? String(answer.year) : null].filter(Boolean).join(' · ') : ''
  const parts = ok ? pointsBreakdown(result.basePoints, result.hints) : null
  return (
    <m.section
      ref={ref}
      aria-label="Round result"
      initial={{ y: '110%' }}
      animate={{ y: 0 }}
      exit={{ y: '110%' }}
      transition={{ type: 'spring', stiffness: 380, damping: 34 }}
      className={`fixed inset-x-0 bottom-0 z-30 border-t-4 pb-[max(1rem,env(safe-area-inset-bottom))] ${
        ok ? 'border-mint bg-[#0f2b2a]' : 'border-coral bg-[#2e1230]'
      }`}
    >
      <div className="mx-auto flex max-w-xl flex-col gap-3 px-4 pt-4 sm:flex-row sm:items-center sm:gap-4 sm:px-6">
        <div className="flex min-w-0 flex-1 items-start gap-3">
          <m.span
            initial={{ scale: 0, rotate: -45 }}
            animate={{ scale: 1, rotate: 0 }}
            transition={{ type: 'spring', stiffness: 500, damping: 15, delay: 0.1 }}
            className={`grid size-12 shrink-0 place-items-center rounded-full ${ok ? 'bg-mint text-ink' : 'bg-coral text-ink'}`}
            aria-hidden="true"
          >
            <Icon name={ok ? 'check' : result.outcome === 'timeout' ? 'clock' : 'close'} size={28} strokeWidth={3} />
          </m.span>
          <div className="min-w-0 flex-1">
            <h2 className={`font-display text-2xl font-bold ${ok ? 'text-mint' : 'text-coral'}`}>{title}</h2>
            {answer && (
              <p className="line-clamp-2 text-cloud [overflow-wrap:anywhere]">
                <span className="text-mist">{ok ? 'It’s ' : 'It was '}</span>
                <strong className="font-semibold">{answer.title}</strong>
                <span className="text-mist"> by </span>
                <span className="font-medium">{answer.artist}</span>
              </p>
            )}
            {details && <p className="truncate text-sm text-mist">{details}</p>}
            <div className="mt-2 flex flex-wrap gap-1.5 text-sm font-semibold">
              {ok && parts ? (
                <>
                  <Chip tone="sun">+{result.points} pts</Chip>
                  <Chip tone="mist">
                    <span className="sr-only">Breakdown: </span>
                    {RULES.basePoints}
                    {parts.speed !== null && parts.speed > 0 ? ` + ${parts.speed} speed` : ''}
                    {parts.penalty > 0 ? ` − ${parts.penalty} hints` : ''}
                    {parts.speed === null ? ' (min 10)' : ''}
                    {result.multiplier > 1 ? ` × ${result.multiplier} streak` : ''}
                  </Chip>
                </>
              ) : (
                <>
                  {result.wrongGuesses.length > 0 && result.outcome !== 'wrong' && (
                    <Chip tone="mist">
                      {result.wrongGuesses.length} wrong {result.wrongGuesses.length === 1 ? 'guess' : 'guesses'}
                    </Chip>
                  )}
                  {result.heartLost ? (
                    <Chip tone="coral">
                      <Icon name="heart" size={14} filled />
                      −1 heart{hearts === 0 ? ' · no hearts left' : ''}
                    </Chip>
                  ) : (
                    <Chip tone="mist">No heart lost</Chip>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
        <button
          ref={continueRef}
          type="button"
          autoFocus={autoFocus}
          onClick={onContinue}
          className={`btn-chunk w-full sm:w-auto sm:min-w-44 ${ok ? 'btn-mint' : 'btn-coral'}`}
        >
          {cta} <Icon name="arrow" />
        </button>
      </div>
    </m.section>
  )
}

const TONES = {
  sun: 'bg-sun text-ink',
  mist: 'bg-white/10 text-cloud',
  coral: 'bg-[#4a1838] text-[#ffa3a3]',
} as const

function Chip({ tone, children }: { tone: keyof typeof TONES; children: ReactNode }) {
  return <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 ${TONES[tone]}`}>{children}</span>
}
