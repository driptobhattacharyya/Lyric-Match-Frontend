/** Shapes shared by the API client, the reducer and the UI. Mirrors docs/api.md. */

export type ApiMode = 'type' | 'choice'
/** Player-facing difficulty. Easy = multiple choice, Pro = type the title. */
export type Difficulty = 'easy' | 'pro'

export const API_MODE: Record<Difficulty, ApiMode> = { easy: 'choice', pro: 'type' }
export const DIFFICULTY_OF: Record<ApiMode, Difficulty> = { choice: 'easy', type: 'pro' }

export interface Answer {
  songId: string
  title: string
  artist: string
  year: number | null
  /** Film the song is from (Hindi film songs), otherwise null. */
  film: string | null
}

export interface Pack {
  id: string
  name: string
  count: number
}

export interface Language {
  id: string
  name: string
  packs: Pack[]
}

export interface Meta {
  languages: Language[]
  leaderboard: boolean
  roundsPerGame: number
  roundSeconds: Record<ApiMode, number>
}

/** POST /api/games: mode, packs and exclude are fixed for the whole game. */
export interface GameInfo {
  gameToken: string
  mode: ApiMode
  roundsPerGame: number
  hearts: number
  /** 1 in choice mode, 3 in type mode. */
  maxAttempts: number
}

export interface RoundPayload {
  roundToken: string
  /** 0-based position of this round in its game (server-issued, strictly in order). */
  index: number
  lyrics: string
  mode: ApiMode
  language: string
  packId: string
  titleLength: number
  titleMask: string
  options: string[] | null
  timeLimitSeconds: number
  attemptsLeft: number
  heartsLeft: number
}

export type HintKind = 'letters' | 'artist'

export type HintResponse = { kind: 'letters'; titleMask: string } | { kind: 'artist'; artist: string }

/** POST /api/rounds/check. Hearts, game over and points are authoritative. */
export interface CheckResponse {
  correct: boolean
  /** The round is over (right answer, attempts used up, or the check arrived too late). */
  closed: boolean
  attemptsLeft: number
  heartsLeft: number
  gameOver: boolean
  /** Server-computed base points (0 on a miss). */
  points: number
  /** Filled in once the round is closed. */
  answer: Answer | null
}

export interface RevealResponse {
  heartsLeft: number
  gameOver: boolean
  points: number
  answer: Answer
}

export interface ScoreSubmission {
  id: string
  score: number
  correct: number
  rounds: number
  rank: number
}

export type Period = 'all' | 'week' | 'day'

export interface LeaderboardEntry {
  rank: number
  name: string
  score: number
  correct: number
  rounds: number
  createdAt: string
}

export type ErrorCode =
  | 'bad_request'
  | 'invalid_token'
  | 'rate_limited'
  | 'llm_unavailable'
  | 'leaderboard_unavailable'
  | 'duplicate_game'
  | 'game_over'
  | 'round_closed'
  | 'not_found'
  | 'internal_error'
  | 'network'
  | 'timeout'

export interface ApiFailure {
  code: ErrorCode
  message: string
}

/**
 * How a finished round ended. `wrong`: attempts used up. `timeout`: the clock ran
 * out (or the server got the guess too late). `expired`: the round token was
 * lost and the server counts the round as a miss; there is no answer to show.
 */
export type RoundOutcome = 'correct' | 'wrong' | 'timeout' | 'skipped' | 'expired'

export interface HintUsage {
  lettersLevel: 0 | 1 | 2 | 3
  artist: boolean
}

export interface RoundResult {
  index: number
  outcome: RoundOutcome
  /** Null only for an `expired` round. */
  answer: Answer | null
  language: string
  packId: string
  /** Milliseconds the (client) clock ran before the round ended. */
  timeMs: number
  hints: HintUsage
  wrongGuesses: string[]
  /** Streak value after this round (0 when the round was lost). */
  streak: number
  /** Base points from the server. */
  basePoints: number
  /** Streak multiplier applied to this round (1 on a miss). */
  multiplier: number
  /** Points after the multiplier: what the server computes for the game. */
  points: number
  /** Hearts left after this round (server value). */
  heartsLeft: number
  /** This round cost a heart (server hearts went down). */
  heartLost: boolean
}
