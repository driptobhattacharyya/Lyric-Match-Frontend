import { m } from 'motion/react'
import { useEffect, useEffectEvent } from 'react'

interface Props {
  options: string[]
  /** Accepting a pick right now. */
  interactive: boolean
  /** Number keys may pick (false while a dialog is open). */
  shortcuts: boolean
  /** Option being judged by the server. */
  pending: string | null
  /** The option picked this round, once judged wrong. */
  picked: string | null
  /** Revealed title once the round is over. */
  answerTitle: string | null
  onPick: (option: string) => void
}

const norm = (s: string) => s.trim().toLowerCase()

type OptionState = 'idle' | 'pending' | 'wrong' | 'right' | 'dim'

const TONE: Record<OptionState, string> = {
  idle: 'btn-ghost',
  pending: 'btn-aqua',
  wrong: 'btn-coral',
  right: 'btn-mint',
  dim: 'btn-ghost',
}

/** True while any modal dialog is on screen (keys must never act on the page behind it). */
const dialogOpen = () => document.querySelector('[aria-modal="true"]') !== null

/**
 * Four big tappable options; number keys 1-4 pick too. One pick per round: a wrong pick
 * closes the round as a miss and the right answer is revealed.
 */
export function ChoiceAnswers({ options, interactive, shortcuts, pending, picked, answerTitle, onPick }: Props) {
  const pick = (opt: string) => {
    if (!interactive) return
    onPick(opt)
  }

  const onKey = useEffectEvent((e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.repeat || e.defaultPrevented) return
    if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return
    if (dialogOpen()) return
    const n = Number(e.key)
    if (Number.isInteger(n) && n >= 1 && n <= options.length) {
      e.preventDefault()
      pick(options[n - 1])
    }
  })

  const listening = interactive && shortcuts
  useEffect(() => {
    if (!listening) return
    const h = (e: KeyboardEvent) => onKey(e)
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [listening])

  return (
    <div>
      <p id="choice-help" className="mb-2 text-center font-display text-sm font-semibold tracking-wider text-mist uppercase">
        Pick the title · one try <span className="hidden normal-case sm:inline">· keys 1–4</span>
      </p>
      <ul className="grid gap-3 sm:grid-cols-2" aria-describedby="choice-help">
        {options.map((opt, i) => {
          const isAnswer = answerTitle !== null && norm(opt) === norm(answerTitle)
          const isWrong = picked !== null && norm(opt) === norm(picked) && !isAnswer
          const state: OptionState = isAnswer
            ? 'right'
            : isWrong
              ? 'wrong'
              : answerTitle !== null
                ? 'dim'
                : pending === opt
                  ? 'pending'
                  : 'idle'
          const light = state === 'idle' || state === 'dim'
          return (
            <m.li
              key={opt}
              initial={{ opacity: 0, y: 16 }}
              animate={
                state === 'wrong'
                  ? { opacity: 1, y: 0, x: [0, -10, 10, -7, 7, 0] }
                  : state === 'right'
                    ? { opacity: 1, y: 0, scale: [1, 1.07, 1] }
                    : { opacity: 1, y: 0 }
              }
              transition={{ delay: answerTitle !== null ? 0 : 0.2 + i * 0.06, duration: state === 'wrong' ? 0.45 : 0.3 }}
            >
              <button
                type="button"
                onClick={() => pick(opt)}
                aria-disabled={!interactive}
                className={`btn-chunk ${TONE[state]} min-h-16 w-full justify-start px-4 py-3 text-left normal-case ${
                  state === 'pending' ? 'animate-pulse' : ''
                } ${state === 'dim' ? 'border-dashed' : ''} ${!interactive ? 'cursor-default' : ''}`}
              >
                <kbd
                  className={`grid size-8 shrink-0 place-items-center rounded-lg border-2 font-display text-base ${
                    light ? 'border-line-strong text-mist' : 'border-ink/30 text-ink'
                  }`}
                  aria-hidden="true"
                >
                  {isWrong ? '✕' : isAnswer ? '✓' : i + 1}
                </kbd>
                <span
                  className={`text-lg leading-tight font-semibold break-words ${
                    state === 'dim' ? 'text-mist' : light ? 'text-cloud' : 'text-ink'
                  } ${isWrong ? 'line-through decoration-ink/50 decoration-2' : ''}`}
                >
                  {opt}
                </span>
                {isWrong && <span className="sr-only">, your pick, wrong</span>}
                {isAnswer && <span className="sr-only">, correct answer</span>}
              </button>
            </m.li>
          )
        })}
      </ul>
    </div>
  )
}
