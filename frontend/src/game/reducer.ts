/**
 * The whole game as one pure state machine (API contract v2, docs/api.md).
 *
 * Async work is *described* in state (`request`, tagged with a unique `seq`)
 * and performed by an effect hook, which dispatches the result with the same
 * `seq`. Results whose `seq` (and round id) no longer match are ignored, so a
 * late response can never touch a newer round. Nothing advances on a timer:
 * rounds only move forward on explicit actions.
 *
 * The server owns the game: hearts, attempts, game over and base points always
 * come from its responses. The client only adds the streak multiplier to show a
 * running total (the same integer formula the server uses).
 *
 * The round clock starts when the round arrives and never pauses, like the
 * server's (which measures from when it issued the round, plus a 2 s grace).
 * A time-up that happens while a request is in flight is handled when that
 * request returns. Time is passed in via `at` (epoch ms), so the reducer stays pure.
 */
import { applyGame, emptyProfile, type Profile, type ProgressUpdate } from './progression'
import { RULES, applyStreak, streakMultiplier } from './rules'
import type {
  Answer,
  ApiFailure,
  ApiMode,
  CheckResponse,
  Difficulty,
  GameInfo,
  HintKind,
  HintResponse,
  HintUsage,
  RevealResponse,
  RoundOutcome,
  RoundPayload,
  RoundResult,
} from './types'
import { API_MODE } from './types'

export type Phase =
  | 'idle'
  | 'warming'
  | 'loading'
  | 'guessing'
  | 'checking'
  | 'feedback'
  | 'results'
  | 'error'

export type ServerStatus = 'unknown' | 'ready' | 'down'

export interface Round {
  /** Unique per fetched round (the seq of its fetch), used to validate responses. */
  id: number
  index: number
  data: RoundPayload
  /** The round token never changes in v2 (hints are recorded on the server). */
  token: string
  mask: string
  artist: string | null
  hints: HintUsage
  wrongGuesses: string[]
  /** Server value: guesses left before the round closes as a miss. */
  attemptsLeft: number
  durationMs: number
  /** Epoch ms when time runs out. The clock never pauses. */
  deadline: number
  /** Epoch ms when the round ended (closed, or time ran out), else null. */
  endedAt: number | null
}

/** Outcomes that end a round through POST /api/rounds/reveal. */
export type MissOutcome = 'timeout' | 'skipped'

export type Request =
  | { kind: 'health' }
  | { kind: 'game'; mode: ApiMode; packs: string[]; exclude: string[] }
  | { kind: 'round'; gameToken: string; index: number }
  | { kind: 'hint'; roundId: number; token: string; hint: HintKind; level: number }
  | { kind: 'check'; roundId: number; token: string; guess: string }
  | { kind: 'reveal'; roundId: number; token: string; outcome: MissOutcome }

export interface InFlight {
  seq: number
  req: Request
}

export interface GameError {
  failure: ApiFailure
  /** Request to send when the player presses Retry, or null when the game cannot go on. */
  retry: Request | null
  /** The round was lost (its token expired) and counts as a miss; Retry deals the next one. */
  voided: boolean
}

export interface GameConfig {
  difficulty: Difficulty
  /** Pack ids to draw from; empty means all packs. */
  packs: string[]
  totalRounds: number
}

export interface GameSession {
  token: string
  maxAttempts: number
  /** Hearts the game started with (for the display). */
  maxHearts: number
}

export interface State {
  phase: Phase
  server: ServerStatus
  seq: number
  request: InFlight | null
  /** Work to resume once a warm-up health check succeeds. */
  resume: Request | null
  config: GameConfig
  game: GameSession | null
  /** Server value. */
  hearts: number
  /** Server value: the game has ended (no hearts left or last round played). */
  gameOver: boolean
  streak: number
  score: number
  round: Round | null
  results: RoundResult[]
  /** Song ids seen this session (kept across games), sent as `exclude`. */
  seen: string[]
  error: GameError | null
  /** One-off message for the player (shown as a toast), with a unique id. */
  notice: { id: number; text: string } | null
  profile: Profile
  progress: ProgressUpdate | null
}

export type Action =
  | { type: 'START'; difficulty: Difficulty; packs: string[]; totalRounds: number; at: number }
  | { type: 'HEALTH_OK'; seq: number }
  | { type: 'GAME_OK'; seq: number; game: GameInfo }
  | { type: 'ROUND_OK'; seq: number; data: RoundPayload; at: number }
  | { type: 'HINT'; hint: HintKind; at: number }
  | { type: 'HINT_OK'; seq: number; response: HintResponse; at: number }
  | { type: 'SUBMIT'; guess: string; at: number }
  | { type: 'CHECK_OK'; seq: number; response: CheckResponse; at: number }
  | { type: 'TIME_UP'; roundId: number; at: number }
  | { type: 'SKIP'; at: number }
  | { type: 'REVEAL_OK'; seq: number; response: RevealResponse; at: number }
  | { type: 'REQUEST_FAIL'; seq: number; failure: ApiFailure; at: number; today: string }
  | { type: 'CONTINUE'; today: string }
  | { type: 'RETRY' }
  /** Leave a game that cannot go on (its token is gone): show results if any round was played. */
  | { type: 'END'; today: string }
  | { type: 'QUIT' }
  /** Re-check the server from the start screen. */
  | { type: 'PING' }

export function initialState(profile: Profile = emptyProfile(), seen: string[] = []): State {
  return {
    phase: 'idle',
    server: 'unknown',
    seq: 1,
    // Warm the (possibly sleeping) backend as soon as the app loads.
    request: { seq: 1, req: { kind: 'health' } },
    resume: null,
    config: { difficulty: 'easy', packs: [], totalRounds: RULES.defaultRounds },
    game: null,
    hearts: RULES.hearts,
    gameOver: false,
    streak: 0,
    score: 0,
    round: null,
    results: [],
    seen,
    error: null,
    notice: null,
    profile,
    progress: null,
  }
}

// ---------------------------------------------------------------- clock helpers

export function remainingAt(round: Round, now: number): number {
  return Math.max(0, round.deadline - (round.endedAt ?? now))
}

export function maxHearts(state: State): number {
  return state.game?.maxHearts ?? RULES.hearts
}

export function maxAttempts(state: State): number {
  return state.game?.maxAttempts ?? RULES.maxAttempts[API_MODE[state.config.difficulty]]
}

// ---------------------------------------------------------------- transitions

/** The server accepts checks up to 2 s after the time limit. */
export const LATE_GRACE_MS = 2000

const nonNegInt = (n: number, fallback: number) => (Number.isFinite(n) && n >= 0 ? Math.floor(n) : fallback)

function issue(state: State, req: Request): State {
  const seq = state.seq + 1
  return { ...state, seq, request: { seq, req } }
}

function gameRequest(state: State): Request {
  return {
    kind: 'game',
    mode: API_MODE[state.config.difficulty],
    packs: state.config.packs,
    exclude: state.seen.slice(-RULES.maxExclude),
  }
}

function nextRequest(state: State): Request {
  return state.game ? { kind: 'round', gameToken: state.game.token, index: state.results.length } : gameRequest(state)
}

function phaseFor(req: Request): Phase {
  switch (req.kind) {
    case 'health':
      return 'warming'
    case 'game':
    case 'round':
      return 'loading'
    case 'hint':
      return 'guessing'
    case 'check':
    case 'reveal':
      return 'checking'
  }
}

function run(state: State, req: Request): State {
  return { ...issue(state, req), phase: phaseFor(req), error: null }
}

function notify(state: State, text: string): State {
  return { ...state, notice: { id: state.seq, text } }
}

function beginRound(state: State, id: number, data: RoundPayload, at: number): State {
  const fallback = RULES.defaultRoundSeconds[data.mode] ?? RULES.defaultRoundSeconds.type
  const seconds = data.timeLimitSeconds > 0 ? data.timeLimitSeconds : fallback
  const durationMs = seconds * 1000
  const round: Round = {
    id,
    index: data.index,
    data,
    token: data.roundToken,
    mask: data.titleMask,
    artist: null,
    hints: { lettersLevel: 0, artist: false },
    wrongGuesses: [],
    attemptsLeft: nonNegInt(data.attemptsLeft, maxAttempts(state)),
    durationMs,
    deadline: at + durationMs,
    endedAt: null,
  }
  return {
    ...state,
    phase: 'guessing',
    request: null,
    round,
    hearts: nonNegInt(data.heartsLeft, state.hearts),
    error: null,
    server: 'ready',
  }
}

function warm(state: State, plan: Request | null): State {
  const pending = state.request?.req.kind === 'health'
  const next = pending ? state : issue(state, { kind: 'health' })
  return { ...next, phase: 'warming', resume: plan, error: null }
}

function fail(state: State, failure: ApiFailure, retry: Request | null, voided = false): State {
  const offline = failure.code === 'network' || failure.code === 'timeout'
  return {
    ...state,
    phase: 'error',
    request: null,
    error: { failure, retry, voided },
    server: offline ? 'down' : state.server,
  }
}

function addSeen(seen: string[], songId: string): string[] {
  return seen.includes(songId) ? seen : [...seen, songId].slice(-RULES.maxExclude)
}

interface Closing {
  outcome: RoundOutcome
  answer: Answer | null
  basePoints: number
  heartsLeft: number
  gameOver: boolean
  at: number
}

/** Records the closed round with the server's verdict and shows the feedback sheet. */
function finishRound(state: State, c: Closing): State {
  const round = state.round
  if (!round) return state
  const correct = c.outcome === 'correct'
  const streak = correct ? state.streak + 1 : 0
  const points = correct ? applyStreak(c.basePoints, streak) : 0
  const endedAt = Math.min(round.endedAt ?? c.at, round.deadline)
  const hearts = nonNegInt(c.heartsLeft, state.hearts)
  const result: RoundResult = {
    index: round.index,
    outcome: c.outcome,
    answer: c.answer,
    language: round.data.language,
    packId: round.data.packId,
    timeMs: Math.max(0, endedAt - (round.deadline - round.durationMs)),
    hints: round.hints,
    wrongGuesses: round.wrongGuesses,
    streak,
    basePoints: correct ? c.basePoints : 0,
    multiplier: correct ? streakMultiplier(streak) : 1,
    points,
    heartsLeft: hearts,
    heartLost: hearts < state.hearts,
  }
  return {
    ...state,
    phase: c.answer ? 'feedback' : state.phase,
    request: null,
    hearts,
    gameOver: state.gameOver || c.gameOver || hearts <= 0,
    streak,
    score: state.score + points,
    results: [...state.results, result],
    seen: c.answer ? addSeen(state.seen, c.answer.songId) : state.seen,
    round: c.answer ? { ...round, endedAt } : null,
  }
}

export function isGameOver(state: State): boolean {
  return state.gameOver
}

function startGame(state: State, config: GameConfig): State {
  const fresh: State = {
    ...state,
    config,
    game: null,
    hearts: RULES.hearts,
    gameOver: false,
    streak: 0,
    score: 0,
    round: null,
    results: [],
    error: null,
    notice: null,
    progress: null,
    resume: null,
  }
  const first = gameRequest(fresh)
  if (fresh.server === 'ready') return run(fresh, first)
  return warm(fresh, first)
}

/** Ends the game and shows results (or goes home if nothing was played). */
function toResults(state: State, today: string): State {
  if (state.results.length === 0) return quit(state)
  const progress = applyGame(
    state.profile,
    {
      difficulty: state.config.difficulty,
      results: state.results,
      score: state.score,
      totalRounds: state.config.totalRounds,
    },
    today,
  )
  return {
    ...state,
    phase: 'results',
    gameOver: true,
    round: null,
    request: null,
    error: null,
    profile: progress.profile,
    progress,
  }
}

function quit(state: State): State {
  return {
    ...state,
    phase: 'idle',
    request: state.request?.req.kind === 'health' ? state.request : null,
    resume: null,
    round: null,
    error: null,
  }
}

/** Ask the server to close an open round as a miss (time up or skip). */
function reveal(state: State, round: Round, outcome: MissOutcome, at: number): State {
  const ended: Round = outcome === 'timeout' ? { ...round, endedAt: round.deadline } : { ...round, endedAt: Math.min(at, round.deadline) }
  return run({ ...state, round: ended }, { kind: 'reveal', roundId: round.id, token: round.token, outcome })
}

/** The in-flight request, if it is the one `seq` answers and of the given kind. */
function inflight<K extends Request['kind']>(state: State, seq: number, kind: K): Extract<Request, { kind: K }> | null {
  const r = state.request
  if (!r || r.seq !== seq || r.req.kind !== kind) return null
  return r.req as Extract<Request, { kind: K }>
}

/** The current round, if `roundId` still names it. */
function currentRound(state: State, roundId: number): Round | null {
  return state.round && state.round.id === roundId ? state.round : null
}

const isOpen = (r: Round) => r.endedAt === null

export function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'START': {
      if (state.phase !== 'idle' && state.phase !== 'results') return state
      const totalRounds = Math.max(1, Math.floor(action.totalRounds) || RULES.defaultRounds)
      return startGame(state, { difficulty: action.difficulty, packs: [...action.packs], totalRounds })
    }

    case 'HEALTH_OK': {
      if (!inflight(state, action.seq, 'health')) return state
      const ready: State = { ...state, server: 'ready', request: null }
      if (state.phase !== 'warming') return ready
      const plan = state.resume ?? nextRequest(state)
      return run({ ...ready, resume: null }, plan)
    }

    case 'GAME_OK': {
      if (!inflight(state, action.seq, 'game') || state.phase !== 'loading') return state
      const g = action.game
      const hearts = Math.max(1, nonNegInt(g.hearts, RULES.hearts))
      const next: State = {
        ...state,
        game: {
          token: g.gameToken,
          maxAttempts: Math.max(1, nonNegInt(g.maxAttempts, maxAttempts(state))),
          maxHearts: hearts,
        },
        hearts,
        gameOver: false,
        config: { ...state.config, totalRounds: Math.max(1, nonNegInt(g.roundsPerGame, state.config.totalRounds)) },
      }
      return run(next, { kind: 'round', gameToken: g.gameToken, index: 0 })
    }

    case 'ROUND_OK': {
      if (!inflight(state, action.seq, 'round') || state.phase !== 'loading') return state
      const next = beginRound(state, action.seq, action.data, action.at)
      // A voided round is closed as a miss by the server when this one is issued: the hearts it cost show up here.
      const last = state.results[state.results.length - 1]
      if (last?.outcome === 'expired' && next.hearts < state.hearts) {
        const fixed: RoundResult = { ...last, heartsLeft: next.hearts, heartLost: true }
        return { ...next, results: [...state.results.slice(0, -1), fixed] }
      }
      return next
    }

    case 'HINT': {
      const r = state.round
      if (state.phase !== 'guessing' || !r || !isOpen(r) || state.request) return state
      if (action.hint === 'artist' && r.hints.artist) return state
      if (action.hint === 'letters' && r.hints.lettersLevel >= RULES.maxLetterLevel) return state
      if (remainingAt(r, action.at) <= 0) return state
      const level = action.hint === 'letters' ? r.hints.lettersLevel + 1 : 1
      return issue(state, { kind: 'hint', roundId: r.id, token: r.token, hint: action.hint, level })
    }

    case 'HINT_OK': {
      const req = inflight(state, action.seq, 'hint')
      const r = req && currentRound(state, req.roundId)
      if (!req || !r) return state
      const res = action.response
      const updated: Round =
        res.kind === 'letters'
          ? {
              ...r,
              mask: res.titleMask,
              hints: { ...r.hints, lettersLevel: Math.min(RULES.maxLetterLevel, req.level) as HintUsage['lettersLevel'] },
            }
          : { ...r, artist: res.artist, hints: { ...r.hints, artist: true } }
      const next: State = { ...state, request: null, phase: 'guessing', round: updated }
      // The clock ran out while the hint was in flight.
      if (action.at >= updated.deadline) return reveal(next, updated, 'timeout', action.at)
      return next
    }

    case 'SUBMIT': {
      const r = state.round
      const guess = action.guess.trim().slice(0, 200)
      if (state.phase !== 'guessing' || !r || !isOpen(r) || state.request || !guess) return state
      if (remainingAt(r, action.at) <= 0) return state
      // Choice mode: one pick only, the same option can't be sent twice anyway.
      return run(state, { kind: 'check', roundId: r.id, token: r.token, guess })
    }

    case 'CHECK_OK': {
      const req = inflight(state, action.seq, 'check')
      const r = req && currentRound(state, req.roundId)
      if (!req || !r) return state
      const res = action.response
      // A miss with attempts to spare means the server got the guess after the time limit (+2 s grace):
      // the guess was not judged, so it is not a wrong guess.
      const late = res.closed && !res.correct && (res.attemptsLeft > 0 || action.at > r.deadline + LATE_GRACE_MS)
      const wrongGuesses = res.correct || late ? r.wrongGuesses : [...r.wrongGuesses, req.guess]
      const withGuess: State = {
        ...state,
        round: { ...r, wrongGuesses, attemptsLeft: nonNegInt(res.attemptsLeft, Math.max(0, r.attemptsLeft - 1)) },
      }
      if (res.closed) {
        return finishRound(withGuess, {
          outcome: res.correct ? 'correct' : late ? 'timeout' : 'wrong',
          answer: res.answer,
          basePoints: res.correct ? res.points : 0,
          heartsLeft: res.heartsLeft,
          gameOver: res.gameOver,
          at: action.at,
        })
      }
      // Wrong with attempts left: the round goes on, the clock never stopped.
      const next: State = {
        ...withGuess,
        request: null,
        phase: 'guessing',
        hearts: nonNegInt(res.heartsLeft, state.hearts),
        gameOver: state.gameOver || res.gameOver,
      }
      if (action.at >= r.deadline) return reveal(next, next.round!, 'timeout', action.at)
      return next
    }

    case 'TIME_UP': {
      const r = currentRound(state, action.roundId)
      if (state.phase !== 'guessing' || !r || !isOpen(r) || state.request) return state
      if (action.at < r.deadline) return state
      return reveal(state, r, 'timeout', action.at)
    }

    case 'SKIP': {
      const r = state.round
      if (state.phase !== 'guessing' || !r || !isOpen(r) || state.request) return state
      return reveal(state, r, 'skipped', action.at)
    }

    case 'REVEAL_OK': {
      const req = inflight(state, action.seq, 'reveal')
      if (!req || !currentRound(state, req.roundId)) return state
      const res = action.response
      // A round that had already closed as correct (e.g. answered in another tab) keeps its points.
      const correct = res.points > 0
      return finishRound(state, {
        outcome: correct ? 'correct' : req.outcome,
        answer: res.answer,
        basePoints: correct ? res.points : 0,
        heartsLeft: res.heartsLeft,
        gameOver: res.gameOver,
        at: action.at,
      })
    }

    case 'REQUEST_FAIL': {
      const current = state.request
      if (!current || current.seq !== action.seq) return state
      const req = current.req
      const code = action.failure.code
      if (req.kind === 'health') {
        const down: State = { ...state, server: 'down', request: null }
        if (state.phase !== 'warming') return down
        return fail(down, action.failure, state.resume ?? nextRequest(state))
      }
      if (req.kind === 'hint' && code !== 'round_closed' && code !== 'game_over' && code !== 'invalid_token') {
        // A failed hint costs nothing: stay in the round (the clock keeps running).
        const next: State = notify({ ...state, request: null }, action.failure.message)
        const r = state.round
        if (r && isOpen(r) && action.at >= r.deadline) return reveal(next, r, 'timeout', action.at)
        return next
      }
      if (code === 'game_over') {
        // The server says the game has ended (hearts gone or all rounds played).
        return toResults({ ...state, gameOver: true, round: null }, action.today)
      }
      if (code === 'round_closed' && (req.kind === 'hint' || req.kind === 'check') && state.round) {
        // The server already closed this round (usually: past the time limit). Reveal is free on a closed round.
        return reveal(state, state.round, 'timeout', action.at)
      }
      if (req.kind === 'game' && code === 'bad_request' && req.packs.length > 0) {
        // Usually a pack that no longer exists (stale settings or cached meta): play every pack instead.
        const all: State = { ...state, config: { ...state.config, packs: [] } }
        return run(notify(all, 'Some packs are gone. Playing all packs.'), { ...req, packs: [] })
      }
      if (code === 'invalid_token') {
        if (req.kind === 'game' || req.kind === 'round') {
          // The game itself is gone (e.g. the server restarted): it cannot go on.
          return fail({ ...state, round: null }, action.failure, null)
        }
        // The round token expired. The server counts the round as a miss once the next one is dealt.
        const lost = state.round
          ? finishRound(state, {
              outcome: 'expired',
              answer: null,
              basePoints: 0,
              heartsLeft: state.hearts,
              gameOver: false,
              at: action.at,
            })
          : state
        return fail({ ...lost, round: null }, action.failure, nextRequest(lost), true)
      }
      // Anything else (network, rate limit, 5xx): Retry resends the same request. The round clock keeps
      // running like the server's; a resent check that lands too late is judged a miss by the server.
      return fail(state, action.failure, req)
    }

    case 'CONTINUE': {
      if (state.phase !== 'feedback') return state
      if (isGameOver(state) || state.results.length >= state.config.totalRounds) return toResults(state, action.today)
      return run({ ...state, round: null }, nextRequest(state))
    }

    case 'RETRY': {
      if (state.phase !== 'error' || !state.error || !state.error.retry) return state
      const plan = state.error.retry
      const code = state.error.failure.code
      // If the server looks asleep or gone, wake it with a patient health check first.
      if (code === 'network' || code === 'timeout') return warm(state, plan)
      return run(state, plan)
    }

    case 'END': {
      if (state.phase !== 'error') return state
      return toResults({ ...state, round: null }, action.today)
    }

    case 'PING': {
      if (state.phase !== 'idle' || state.request) return state
      return { ...issue(state, { kind: 'health' }), server: 'unknown' }
    }

    case 'QUIT': {
      return quit(state)
    }
  }
}
