import { AnimatePresence, m } from 'motion/react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ChoiceAnswers } from '../components/ChoiceAnswers'
import { Equalizer } from '../components/Equalizer'
import { ErrorPanel } from '../components/ErrorPanel'
import { FeedbackBanner } from '../components/FeedbackBanner'
import { Hearts } from '../components/Hearts'
import { HintBar } from '../components/HintBar'
import { IconButton } from '../components/IconButton'
import { LyricCard } from '../components/LyricCard'
import { Modal } from '../components/Modal'
import { RoundClock } from '../components/RoundClock'
import { RoundProgress } from '../components/RoundProgress'
import { StreakChip } from '../components/StreakChip'
import { TitleMask } from '../components/TitleMask'
import { TypeAnswer } from '../components/TypeAnswer'
import { maskLabel } from '../game/mask'
import { packName } from '../game/packs'
import { isGameOver, maxAttempts, maxHearts, type Round, type State } from '../game/reducer'
import { RULES } from '../game/rules'
import { API_MODE, type Meta, type RoundResult } from '../game/types'
import type { GameActions } from '../hooks/useGame'
import { burst } from '../lib/confetti'
import { buzz, sfx } from '../lib/sound'

interface Props {
  state: State
  actions: GameActions
  meta: Meta | null
}

/** Calls `cb` whenever `value` grows (not on mount). */
function useOnIncrease(value: number, cb: (value: number) => void) {
  const prev = useRef(value)
  useEffect(() => {
    if (value > prev.current) cb(value)
    prev.current = value
  })
}

/**
 * While a game is on screen, the browser Back button opens the quit dialog instead of
 * leaving, and closing or reloading the tab asks first.
 */
function useLeaveGuard(onBack: () => void) {
  const back = useRef(onBack)
  useEffect(() => {
    back.current = onBack
  })
  useEffect(() => {
    const marker = { lyricMatchGame: true }
    window.history.pushState(marker, '')
    const onPop = () => {
      window.history.pushState(marker, '')
      back.current()
    }
    const onUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault()
    }
    window.addEventListener('popstate', onPop)
    window.addEventListener('beforeunload', onUnload)
    return () => {
      window.removeEventListener('popstate', onPop)
      window.removeEventListener('beforeunload', onUnload)
      // Drop our extra history entry (same URL, so this does not navigate away).
      if ((window.history.state as { lyricMatchGame?: boolean } | null)?.lyricMatchGame) window.history.back()
    }
  }, [])
}

/** Height of a fixed element, so content under it can still be scrolled into view. */
function useHeight(): [height: number, ref: (node: HTMLElement | null) => (() => void) | undefined] {
  const [height, setHeight] = useState(0)
  const ref = useCallback((node: HTMLElement | null) => {
    if (!node || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(([entry]) => setHeight(Math.ceil(entry.borderBoxSize?.[0]?.blockSize ?? node.offsetHeight)))
    ro.observe(node)
    return () => ro.disconnect()
  }, [])
  return [height, ref]
}

function announcement(state: State, feedback: RoundResult | null): string {
  const { round, config, hearts } = state
  if (feedback) {
    const a = feedback.answer
    const song = a ? ` It was ${a.title} by ${a.artist}.` : ''
    if (feedback.outcome === 'correct') return `Correct!${song} Plus ${feedback.points} points.`
    return `Missed.${song}${feedback.heartLost ? ` Lost a heart, ${hearts} left.` : ''}`
  }
  if (!round || round.endedAt !== null) return ''
  let text = `Round ${round.index + 1} of ${config.totalRounds}.`
  if (round.hints.lettersLevel > 0) text += ` ${maskLabel(round.mask)}.`
  if (round.artist) text += ` Artist: ${round.artist}.`
  return text
}

export function GameScreen({ state, actions, meta }: Props) {
  const { phase, round, results, hearts, streak, score, config, error } = state
  const [confirmQuit, setConfirmQuit] = useState(false)
  const continueRef = useRef<HTMLButtonElement>(null)
  const [bannerHeight, bannerRef] = useHeight()
  const last = results.at(-1)
  const mode = API_MODE[config.difficulty]
  const fallbackMs = (meta?.roundSeconds[mode] ?? RULES.defaultRoundSeconds[mode]) * 1000
  const heartsMax = maxHearts(state)

  useLeaveGuard(() => setConfirmQuit(true))

  useOnIncrease(results.length, () => {
    const r = results.at(-1)
    if (!r || r.outcome !== 'correct') return
    sfx.correct(r.streak)
    buzz(35)
    if (r.streak >= 3 && r.streak % 3 === 0) {
      sfx.streak()
      burst(r.streak >= 6 ? 'big' : 'small')
    }
  })
  useOnIncrease(heartsMax - hearts, () => {
    sfx.heart()
    buzz([60, 40, 60])
  })
  useOnIncrease(round?.wrongGuesses.length ?? 0, () => sfx.wrong())
  useOnIncrease((round?.hints.lettersLevel ?? 0) + (round?.hints.artist ? 1 : 0), () => sfx.hint())

  const showRound = round && (phase === 'guessing' || phase === 'checking' || phase === 'feedback')
  const feedback = phase === 'feedback' && last ? last : null
  const currentIndex = round && phase !== 'feedback' ? round.index : results.length

  return (
    <div
      className="mx-auto flex min-h-dvh w-full max-w-xl flex-col overflow-x-clip px-4 pt-[max(0.75rem,env(safe-area-inset-top))] sm:px-6"
      style={{ paddingBottom: feedback ? Math.max(bannerHeight, 160) + 16 : 32 }}
    >
      <header>
        <h1 className="sr-only">
          Lyric Match, {config.difficulty === 'easy' ? 'Easy' : 'Pro'}, round {Math.min(currentIndex + 1, config.totalRounds)} of{' '}
          {config.totalRounds}
        </h1>
        <div className="flex items-center gap-3 py-2">
          <IconButton icon="close" label="Quit game" onClick={() => setConfirmQuit(true)} />
          <RoundProgress results={results} current={currentIndex} total={config.totalRounds} />
          <Hearts hearts={hearts} max={heartsMax} />
        </div>

        <div className="mt-2 mb-4 flex items-center justify-between gap-3">
          <RoundClock round={showRound ? round : null} fallbackMs={round?.durationMs ?? fallbackMs} onTimeUp={actions.timeUp} />
          <StreakChip streak={streak} />
          <p className="text-right">
            <span className="block font-display text-xs font-semibold tracking-wider text-mist uppercase">Score</span>{' '}
            <m.span
              key={score}
              initial={{ scale: 1.35, color: 'var(--color-sun)' }}
              animate={{ scale: 1, color: 'var(--color-cloud)' }}
              transition={{ type: 'spring', stiffness: 400, damping: 18 }}
              className="block font-display text-2xl font-bold tabular-nums"
            >
              {score.toLocaleString('en-US')}
            </m.span>
          </p>
        </div>
      </header>

      <p className="sr-only" role="status" aria-live="polite">
        {announcement(state, feedback)}
      </p>

      <main className="flex-1">
        <AnimatePresence mode="wait" initial={false}>
          {phase === 'error' && error ? (
            <m.div key="error" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
              <ErrorPanel
                error={error}
                inGame={results.length > 0 || !!round}
                onRetry={actions.retry}
                onQuit={actions.quit}
                onEnd={actions.end}
              />
            </m.div>
          ) : phase === 'warming' ? (
            <m.div key="warming" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
              <Reconnecting onQuit={actions.quit} />
            </m.div>
          ) : showRound ? (
            <m.div
              key={round.id}
              initial={{ opacity: 0, x: 60 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: -60 }}
              transition={{ type: 'spring', stiffness: 320, damping: 32 }}
            >
              <RoundView
                state={state}
                round={round}
                actions={actions}
                meta={meta}
                blocked={confirmQuit}
                answerTitle={feedback ? (feedback.answer?.title ?? null) : null}
              />
            </m.div>
          ) : (
            <m.div key="loading" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
              <LoadingRound index={results.length} total={config.totalRounds} />
            </m.div>
          )}
        </AnimatePresence>
      </main>

      <AnimatePresence>
        {feedback && (
            <FeedbackBanner
              key={feedback.index}
              ref={bannerRef}
              result={feedback}
              gameOver={isGameOver(state) || results.length >= config.totalRounds}
              hearts={hearts}
              autoFocus={!confirmQuit}
              continueRef={continueRef}
              onContinue={actions.next}
            />
        )}
      </AnimatePresence>

      <AnimatePresence>
        {confirmQuit && (
          <Modal title="Quit this game?" onClose={() => setConfirmQuit(false)} restoreFocus={() => continueRef.current}>
            <h2 className="font-display text-2xl font-bold">Quit this game?</h2>
            <p className="mt-1 mb-6 text-mist">This game won’t count towards your stats. Time is still ticking while you decide.</p>
            <div className="flex flex-col gap-3 sm:flex-row-reverse">
              <button type="button" data-autofocus className="btn-chunk btn-aqua flex-1" onClick={() => setConfirmQuit(false)}>
                Keep playing
              </button>
              <button
                type="button"
                className="btn-chunk btn-coral flex-1"
                onClick={() => {
                  setConfirmQuit(false)
                  actions.quit()
                }}
              >
                Quit
              </button>
            </div>
          </Modal>
        )}
      </AnimatePresence>
    </div>
  )
}

function RoundView({
  state,
  round,
  actions,
  meta,
  blocked,
  answerTitle,
}: {
  state: State
  round: Round
  actions: GameActions
  meta: Meta | null
  /** A dialog is open over the round. */
  blocked: boolean
  answerTitle: string | null
}) {
  const { phase, request } = state
  const interactive = phase === 'guessing' && !request && round.endedAt === null && !blocked
  const hintLoading = request?.req.kind === 'hint' ? request.req.hint : null
  const pending = request?.req.kind === 'check' ? request.req.guess : null
  const options = round.data.options
  const language = meta?.languages.find((l) => l.id === round.data.language)?.name ?? round.data.language.toUpperCase()
  const pack = packName(meta, round.data.packId)
  const lyricRef = useRef<HTMLElement>(null)
  const choice = round.data.mode === 'choice' && options

  // Easy mode: put focus on the new lyric so keyboard and screen-reader users start at the round (Pro focuses its input).
  useEffect(() => {
    if (choice && !document.querySelector('[aria-modal="true"]')) lyricRef.current?.focus({ preventScroll: true })
    window.scrollTo({ top: 0 })
  }, [round.id, choice])

  return (
    <div className="space-y-5">
      <LyricCard ref={lyricRef} lyrics={round.data.lyrics} language={round.data.language} label={pack ? `${language} · ${pack}` : language} />
      <div className="space-y-3">
        <TitleMask mask={answerTitle ? revealMask(round.mask, answerTitle) : round.mask} baseMask={round.data.titleMask} />
        {!answerTitle && (
          <HintBar hints={round.hints} artist={round.artist} disabled={!interactive} loading={hintLoading} onHint={actions.hint} />
        )}
      </div>
      {choice ? (
        <ChoiceAnswers
          options={options}
          interactive={interactive}
          shortcuts={!blocked}
          pending={pending}
          picked={round.wrongGuesses[0] ?? null}
          answerTitle={answerTitle}
          onPick={actions.submit}
        />
      ) : (
        !answerTitle && (
          <TypeAnswer
            interactive={interactive}
            checking={pending !== null}
            wrongGuesses={round.wrongGuesses}
            attemptsLeft={round.attemptsLeft}
            maxAttempts={maxAttempts(state)}
            titleLength={round.data.titleLength}
            onSubmit={actions.submit}
            onSkip={actions.skip}
          />
        )
      )}
      {choice && !answerTitle && (
        <div className="flex justify-center">
          <button
            type="button"
            onClick={actions.skip}
            disabled={!interactive}
            className="inline-flex min-h-11 cursor-pointer items-center gap-1.5 rounded-xl px-3 font-display font-semibold text-mist transition hover:text-cloud disabled:cursor-not-allowed disabled:opacity-40"
          >
            Skip · −1 heart
          </button>
        </div>
      )}
    </div>
  )
}

/** After the round, fill the mask with the real title if it lines up. */
function revealMask(mask: string, title: string): string {
  return title.length === mask.length ? title : mask
}

function LoadingRound({ index, total }: { index: number; total: number }) {
  return (
    <div className="space-y-5" role="status" aria-live="polite">
      <div className="card flex flex-col items-center gap-4 px-6 py-10">
        <Equalizer />
        <p className="font-display text-xl font-semibold">
          {index === 0 ? 'Picking your first song…' : index === total - 1 ? 'Cueing up the final round…' : `Cueing up round ${index + 1}…`}
        </p>
        <div className="w-full space-y-2.5" aria-hidden="true">
          <div className="skeleton mx-auto h-5 w-11/12" />
          <div className="skeleton mx-auto h-5 w-9/12" />
          <div className="skeleton mx-auto h-5 w-10/12" />
        </div>
        <p className="animate-fade-late text-center text-sm text-mist">Still spinning… the clock won’t start until the lyric is on screen.</p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2" aria-hidden="true">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="skeleton h-16 rounded-chunk" />
        ))}
      </div>
    </div>
  )
}

function Reconnecting({ onQuit }: { onQuit: () => void }) {
  return (
    <div className="card flex flex-col items-center gap-4 px-6 py-10 text-center" role="status" aria-live="polite">
      <Equalizer bars={7} />
      <h2 className="font-display text-2xl font-bold">Reconnecting…</h2>
      <p className="max-w-xs text-mist">
        <span className="animate-fade-late inline">Waking up the server. </span>
        Your score, hearts and streak are safe. The round clock keeps running.
      </p>
      <button type="button" onClick={onQuit} className="btn-chunk btn-ghost text-base">
        Back to home
      </button>
    </div>
  )
}
