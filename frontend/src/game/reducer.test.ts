import { describe, expect, test } from 'bun:test'
import { initialState, isGameOver, reducer, remainingAt, type Action, type State } from './reducer'
import { scoreGame } from './rules'
import type { Answer, ApiFailure, CheckResponse, GameInfo, RevealResponse, RoundPayload } from './types'

const T0 = 1_000_000
const TODAY = '2026-11-15'

function payload(n: number, mode: 'choice' | 'type' = 'choice', hearts = 3, language = 'en'): RoundPayload {
  return {
    roundToken: `tok-${n}`,
    index: n,
    lyrics: 'Placeholder lyric line one\nPlaceholder lyric line two',
    mode,
    language,
    packId: `${language}-test`,
    titleLength: 9,
    titleMask: '____ ____',
    options: mode === 'choice' ? ['Alpha Song', 'Beta Song', 'Gamma Song', 'Delta Song'] : null,
    timeLimitSeconds: mode === 'choice' ? 20 : 45,
    attemptsLeft: mode === 'choice' ? 1 : 3,
    heartsLeft: hearts,
  }
}

const answer = (n: number): Answer => ({ songId: `song-${n}`, title: 'Alpha Song', artist: 'The Fakes', year: 2010, film: null })

function right(n: number, points: number, hearts = 3, gameOver = false): CheckResponse {
  return { correct: true, closed: true, attemptsLeft: 0, heartsLeft: hearts, gameOver, points, answer: answer(n) }
}
/** A wrong guess that leaves `attemptsLeft` attempts (closes the round at 0). */
function wrong(n: number, attemptsLeft: number, hearts: number, gameOver = false): CheckResponse {
  const closed = attemptsLeft === 0
  return { correct: false, closed, attemptsLeft, heartsLeft: hearts, gameOver, points: 0, answer: closed ? answer(n) : null }
}
const revealed = (n: number, hearts: number, gameOver = false): RevealResponse => ({ heartsLeft: hearts, gameOver, points: 0, answer: answer(n) })

const game = (mode: 'choice' | 'type', rounds = 8): GameInfo => ({
  gameToken: 'game-1',
  mode,
  roundsPerGame: rounds,
  hearts: 3,
  maxAttempts: mode === 'choice' ? 1 : 3,
})

function run(state: State, ...actions: Action[]): State {
  return actions.reduce(reducer, state)
}

const seqOf = (s: State) => s.request!.seq
const fail = (s: State, code: ApiFailure['code'], at = T0): State =>
  reducer(s, { type: 'REQUEST_FAIL', seq: seqOf(s), failure: { code, message: code }, at, today: TODAY })

/** A started game: server warm, POST /api/games answered. */
function start(difficulty: 'easy' | 'pro' = 'easy', totalRounds = 8, packs: string[] = []): State {
  let s = run(initialState(), { type: 'HEALTH_OK', seq: 1 })
  s = reducer(s, { type: 'START', difficulty, packs, totalRounds, at: T0 })
  expect(s.request?.req.kind).toBe('game')
  return reducer(s, { type: 'GAME_OK', seq: seqOf(s), game: game(difficulty === 'easy' ? 'choice' : 'type', totalRounds) })
}

/** Round `n` is on screen. */
function deal(s: State, n: number, at = T0, hearts = s.hearts): State {
  expect(s.phase).toBe('loading')
  expect(s.request?.req).toMatchObject({ kind: 'round', gameToken: 'game-1' })
  return reducer(s, { type: 'ROUND_OK', seq: seqOf(s), data: payload(n, s.config.difficulty === 'easy' ? 'choice' : 'type', hearts), at })
}

function playing(difficulty: 'easy' | 'pro' = 'easy', totalRounds = 8): State {
  return deal(start(difficulty, totalRounds), 0)
}

function answerRight(s: State, n: number, points: number, at = T0 + 1000, gameOver = false): State {
  s = reducer(s, { type: 'SUBMIT', guess: 'Alpha Song', at })
  return reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: right(n, points, s.hearts, gameOver), at })
}

function timeOut(s: State, n: number, gameOver = false): State {
  const r = s.round!
  s = reducer(s, { type: 'TIME_UP', roundId: r.id, at: r.deadline })
  return reducer(s, { type: 'REVEAL_OK', seq: seqOf(s), response: revealed(n, s.hearts - 1, gameOver), at: r.deadline })
}

const next = (s: State) => reducer(s, { type: 'CONTINUE', today: TODAY })

describe('warm-up and game start', () => {
  test('starting while the server sleeps waits for health, then starts a game', () => {
    let s = reducer(initialState(), { type: 'START', difficulty: 'easy', packs: [], totalRounds: 8, at: T0 })
    expect(s.phase).toBe('warming')
    expect(s.request).toEqual({ seq: 1, req: { kind: 'health' } })
    s = reducer(s, { type: 'HEALTH_OK', seq: 1 })
    expect(s.server).toBe('ready')
    expect(s.phase).toBe('loading')
    expect(s.request?.req).toMatchObject({ kind: 'game', mode: 'choice', packs: [], exclude: [] })
  })

  test('the game response sets hearts, attempts and rounds; then round 0 is requested with the game token', () => {
    let s = run(initialState(), { type: 'HEALTH_OK', seq: 1 })
    s = reducer(s, { type: 'START', difficulty: 'pro', packs: ['hi-x'], totalRounds: 8, at: T0 })
    expect(s.request?.req).toMatchObject({ kind: 'game', mode: 'type', packs: ['hi-x'] })
    s = reducer(s, { type: 'GAME_OK', seq: seqOf(s), game: { ...game('type', 5), hearts: 4 } })
    expect(s.config.totalRounds).toBe(5)
    expect(s.hearts).toBe(4)
    expect(s.game).toMatchObject({ token: 'game-1', maxAttempts: 3, maxHearts: 4 })
    expect(s.request?.req).toEqual({ kind: 'round', gameToken: 'game-1', index: 0 })
  })

  test('health failure while warming shows an error; retry warms again and keeps the plan', () => {
    let s = reducer(initialState(), { type: 'START', difficulty: 'pro', packs: ['hi-x'], totalRounds: 8, at: T0 })
    s = fail(s, 'timeout')
    expect(s.phase).toBe('error')
    s = reducer(s, { type: 'RETRY' })
    expect(s.phase).toBe('warming')
    s = reducer(s, { type: 'HEALTH_OK', seq: seqOf(s) })
    expect(s.request?.req).toMatchObject({ kind: 'game', mode: 'type', packs: ['hi-x'] })
  })

  test('health failure on the start screen only marks the server down', () => {
    const s = fail(initialState(), 'network')
    expect(s.phase).toBe('idle')
    expect(s.server).toBe('down')
    expect(reducer(s, { type: 'PING' }).request?.req.kind).toBe('health')
  })

  test('an unknown pack falls back to all packs instead of looping on the same error', () => {
    let s = run(initialState(), { type: 'HEALTH_OK', seq: 1 })
    s = reducer(s, { type: 'START', difficulty: 'easy', packs: ['en-retired'], totalRounds: 8, at: T0 })
    s = fail(s, 'bad_request')
    expect(s.phase).toBe('loading')
    expect(s.request?.req).toMatchObject({ kind: 'game', packs: [] })
    expect(s.notice?.text).toMatch(/all packs/i)
  })
})

describe('round flow', () => {
  test('the clock starts when the round arrives and never pauses', () => {
    let s = playing('pro')
    expect(s.phase).toBe('guessing')
    expect(s.round?.deadline).toBe(T0 + 45_000)
    expect(s.round?.attemptsLeft).toBe(3)
    s = reducer(s, { type: 'HINT', hint: 'letters', at: T0 + 2000 })
    expect(s.round?.deadline).toBe(T0 + 45_000)
    expect(reducer(s, { type: 'SUBMIT', guess: 'x', at: T0 + 3000 })).toBe(s) // a hint is in flight
    expect(remainingAt(s.round!, T0 + 5000)).toBe(40_000)
  })

  test('exclude is sent when the next game starts', () => {
    let s = playing('easy', 1)
    s = next(answerRight(s, 0, 100, T0 + 1000, true))
    expect(s.phase).toBe('results')
    s = reducer(s, { type: 'START', difficulty: 'easy', packs: ['en-a'], totalRounds: 8, at: T0 })
    expect(s.request?.req).toMatchObject({ kind: 'game', packs: ['en-a'], exclude: ['song-0'] })
    expect(s.score).toBe(0)
    expect(s.results).toEqual([])
    expect(s.game).toBeNull()
  })

  test('correct answer applies the streak multiplier to server points', () => {
    let s = playing()
    s = reducer(s, { type: 'SUBMIT', guess: '  Alpha Song ', at: T0 + 4000 })
    expect(s.phase).toBe('checking')
    expect(s.request?.req).toMatchObject({ kind: 'check', guess: 'Alpha Song', token: 'tok-0' })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: right(0, 140), at: T0 + 4200 })
    expect(s.phase).toBe('feedback')
    expect(s.score).toBe(140)
    expect(s.results[0]).toMatchObject({ outcome: 'correct', points: 140, basePoints: 140, streak: 1, heartLost: false })
    expect(s.request).toBeNull()

    s = deal(next(s), 1, T0 + 10_000)
    expect(s.request).toBeNull()
    s = answerRight(s, 1, 105, T0 + 11_000)
    expect(s.results[1]).toMatchObject({ streak: 2, multiplier: 1.1, points: 116 })
    expect(s.score).toBe(256)
  })

  test('client total equals the server formula (105 x 1.3 = 137, integers only)', () => {
    let s = playing('easy', 6)
    const bases = [130, 0, 112, 147, 105, 105]
    bases.forEach((b, i) => {
      if (i > 0) s = deal(next(s), i, T0 + i * 100_000)
      s = b > 0 ? answerRight(s, i, b, T0 + i * 100_000 + 500) : timeOut(s, i)
    })
    const server = scoreGame(bases.map((b) => ({ correct: b > 0, basePoints: b }))).total
    expect(s.score).toBe(server)
    expect(s.results[5].points).toBe(137)
  })

  test('easy: a wrong pick closes the round as a miss, costs a heart and reveals the answer', () => {
    let s = playing('easy')
    expect(s.round?.attemptsLeft).toBe(1)
    s = reducer(s, { type: 'SUBMIT', guess: 'Beta Song', at: T0 + 2000 })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(0, 0, 2), at: T0 + 2300 })
    expect(s.phase).toBe('feedback')
    expect(s.request).toBeNull() // no extra reveal call
    expect(s.hearts).toBe(2)
    expect(s.results[0]).toMatchObject({ outcome: 'wrong', heartLost: true, heartsLeft: 2, wrongGuesses: ['Beta Song'] })
    expect(s.results[0].answer?.title).toBe('Alpha Song')
    expect(reducer(s, { type: 'SUBMIT', guess: 'Alpha Song', at: T0 + 2400 })).toBe(s)
  })

  test('pro: wrong guesses use attempts (no heart) until the third one closes the round', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'SUBMIT', guess: 'nope', at: T0 + 5000 })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(0, 2, 3), at: T0 + 5500 })
    expect(s.phase).toBe('guessing')
    expect(s.hearts).toBe(3)
    expect(s.round).toMatchObject({ attemptsLeft: 2, wrongGuesses: ['nope'], deadline: T0 + 45_000 })
    s = reducer(s, { type: 'SUBMIT', guess: 'nope 2', at: T0 + 6000 })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(0, 1, 3), at: T0 + 6100 })
    expect(s.round?.attemptsLeft).toBe(1)
    s = reducer(s, { type: 'SUBMIT', guess: 'nope 3', at: T0 + 7000 })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(0, 0, 2), at: T0 + 7100 })
    expect(s.phase).toBe('feedback')
    expect(s.hearts).toBe(2)
    expect(s.results[0]).toMatchObject({ outcome: 'wrong', heartLost: true, wrongGuesses: ['nope', 'nope 2', 'nope 3'] })
  })

  test('a right answer after wrong guesses keeps the hearts', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'SUBMIT', guess: 'nope', at: T0 + 5000 })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(0, 2, 3), at: T0 + 5500 })
    s = answerRight(s, 0, 100, T0 + 6000)
    expect(s.results[0]).toMatchObject({ outcome: 'correct', heartLost: false })
    expect(s.hearts).toBe(3)
  })

  test('a check the server got too late closes as a time-out miss', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'SUBMIT', guess: 'Alpha Song', at: T0 + 44_000 })
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: { ...wrong(0, 3, 2), closed: true, answer: answer(0) }, at: T0 + 48_000 })
    expect(s.phase).toBe('feedback')
    expect(s.results[0]).toMatchObject({ outcome: 'timeout', heartLost: true, timeMs: 45_000, wrongGuesses: [] })
  })

  test('server game over (hearts gone) goes to results on Continue', () => {
    let s = playing('easy')
    for (let i = 0; i < 3; i++) {
      if (i > 0) s = deal(next(s), i, T0 + i * 100_000)
      s = reducer(s, { type: 'SUBMIT', guess: 'Beta Song', at: T0 + i * 100_000 + 1000 })
      s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(i, 0, 2 - i, i === 2), at: T0 + i * 100_000 + 1100 })
    }
    expect(s.hearts).toBe(0)
    expect(isGameOver(s)).toBe(true)
    s = next(s)
    expect(s.phase).toBe('results')
    expect(s.progress?.profile.gamesPlayed).toBe(1)
  })

  test('time up reveals, costs a heart (server value) and resets the streak', () => {
    let s = answerRight(playing(), 0, 120)
    s = deal(next(s), 1, T0 + 50_000)
    const r = s.round!
    expect(reducer(s, { type: 'TIME_UP', roundId: r.id, at: r.deadline - 1 })).toBe(s)
    s = timeOut(s, 1)
    expect(s.results[1]).toMatchObject({ outcome: 'timeout', points: 0, streak: 0, heartLost: true })
    expect(s.hearts).toBe(2)
    expect(s.streak).toBe(0)
  })

  test('skip costs a heart too', () => {
    let s = playing()
    s = reducer(s, { type: 'SKIP', at: T0 + 3000 })
    expect(s.request?.req).toMatchObject({ kind: 'reveal', outcome: 'skipped' })
    s = reducer(s, { type: 'REVEAL_OK', seq: seqOf(s), response: revealed(0, 2), at: T0 + 3100 })
    expect(s.hearts).toBe(2)
    expect(s.results[0]).toMatchObject({ outcome: 'skipped', timeMs: 3000 })
  })

  test('game ends after the last round', () => {
    let s = playing('easy', 2)
    s = answerRight(s, 0, 100)
    expect(isGameOver(s)).toBe(false)
    s = deal(next(s), 1)
    s = answerRight(s, 1, 100, T0 + 1000, true)
    expect(isGameOver(s)).toBe(true)
    s = next(s)
    expect(s.phase).toBe('results')
    expect(s.score).toBe(210)
  })

  test('a 409 game_over on the next round goes to results', () => {
    let s = answerRight(playing('easy', 8), 0, 100)
    s = fail(next(s), 'game_over')
    expect(s.phase).toBe('results')
    expect(s.results).toHaveLength(1)
  })
})

describe('hints', () => {
  test('hints keep the round token, replace the mask and do not stop the clock', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'HINT', hint: 'letters', at: T0 + 2000 })
    expect(s.request?.req).toMatchObject({ kind: 'hint', hint: 'letters', level: 1, token: 'tok-0' })
    s = reducer(s, { type: 'HINT_OK', seq: seqOf(s), response: { kind: 'letters', titleMask: 'A___ ____' }, at: T0 + 2500 })
    expect(s.round).toMatchObject({ mask: 'A___ ____', token: 'tok-0', hints: { lettersLevel: 1, artist: false }, deadline: T0 + 45_000 })
    s = reducer(s, { type: 'HINT', hint: 'artist', at: T0 + 3000 })
    s = reducer(s, { type: 'HINT_OK', seq: seqOf(s), response: { kind: 'artist', artist: 'The Fakes' }, at: T0 + 3100 })
    expect(s.round?.artist).toBe('The Fakes')
    s = reducer(s, { type: 'SUBMIT', guess: 'x', at: T0 + 4000 })
    expect(s.request?.req).toMatchObject({ kind: 'check', token: 'tok-0' })
  })

  test('letters stop at level 3 and artist only once', () => {
    let s = playing('pro')
    for (let lvl = 1; lvl <= 3; lvl++) {
      s = reducer(s, { type: 'HINT', hint: 'letters', at: T0 })
      s = reducer(s, { type: 'HINT_OK', seq: seqOf(s), response: { kind: 'letters', titleMask: 'm' }, at: T0 })
    }
    expect(s.round?.hints.lettersLevel).toBe(3)
    expect(reducer(s, { type: 'HINT', hint: 'letters', at: T0 })).toBe(s)
  })

  test('time running out while a hint is in flight reveals when it returns', () => {
    let s = playing('easy')
    const r = s.round!
    s = reducer(s, { type: 'HINT', hint: 'artist', at: T0 + 19_500 })
    expect(reducer(s, { type: 'TIME_UP', roundId: r.id, at: r.deadline })).toBe(s)
    s = reducer(s, { type: 'HINT_OK', seq: seqOf(s), response: { kind: 'artist', artist: 'X' }, at: r.deadline + 300 })
    expect(s.request?.req).toMatchObject({ kind: 'reveal', outcome: 'timeout' })
  })

  test('a failed hint costs nothing and keeps the round going', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'HINT', hint: 'artist', at: T0 })
    s = fail(s, 'rate_limited')
    expect(s.phase).toBe('guessing')
    expect(s.request).toBeNull()
    expect(s.notice).not.toBeNull()
  })

  test('round_closed on a hint closes the round through reveal', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'HINT', hint: 'artist', at: T0 })
    s = fail(s, 'round_closed', T0 + 47_500)
    expect(s.request?.req).toMatchObject({ kind: 'reveal' })
  })
})

describe('stale responses and failures', () => {
  test('responses for an old seq or a replaced round are ignored', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'SUBMIT', guess: 'x', at: T0 + 1000 })
    const stale = seqOf(s)
    s = reducer(s, { type: 'QUIT' })
    expect(reducer(s, { type: 'CHECK_OK', seq: stale, response: right(0, 100), at: T0 })).toBe(s)

    let g = playing('pro')
    g = reducer(g, { type: 'SUBMIT', guess: 'x', at: T0 + 1000 })
    expect(reducer(g, { type: 'CHECK_OK', seq: seqOf(g) + 5, response: right(0, 100), at: T0 })).toBe(g)
    expect(reducer(g, { type: 'REVEAL_OK', seq: seqOf(g), response: revealed(0, 3), at: T0 })).toBe(g)
  })

  test('network failure: retry warms the server then resends the same check; the clock kept running', () => {
    let s = playing('pro')
    s = reducer(s, { type: 'SUBMIT', guess: 'x', at: T0 + 3000 })
    s = fail(s, 'network', T0 + 4000)
    expect(s.phase).toBe('error')
    expect(s.server).toBe('down')
    expect(s.round?.deadline).toBe(T0 + 45_000)
    s = reducer(s, { type: 'RETRY' })
    expect(s.phase).toBe('warming')
    s = reducer(s, { type: 'HEALTH_OK', seq: seqOf(s) })
    expect(s.phase).toBe('checking')
    expect(s.request?.req).toMatchObject({ kind: 'check', guess: 'x' })
    // The retried check comes back after the deadline with attempts left: the client reveals.
    s = reducer(s, { type: 'CHECK_OK', seq: seqOf(s), response: wrong(0, 2, 3), at: T0 + 46_000 })
    expect(s.request?.req).toMatchObject({ kind: 'reveal', outcome: 'timeout' })
  })

  test('rate limit retries directly; round fetch failures keep progress', () => {
    let s = answerRight(playing(), 0, 100)
    s = fail(next(s), 'rate_limited')
    expect(s.phase).toBe('error')
    expect(s.score).toBe(100)
    s = reducer(s, { type: 'RETRY' })
    expect(s.phase).toBe('loading')
    expect(s.request?.req).toMatchObject({ kind: 'round', index: 1 })
  })

  test('an expired round token voids the round as a miss; retry deals the next round', () => {
    let s = playing()
    s = reducer(s, { type: 'SUBMIT', guess: 'Alpha Song', at: T0 + 1000 })
    s = fail(s, 'invalid_token')
    expect(s.error?.voided).toBe(true)
    expect(s.round).toBeNull()
    expect(s.results[0]).toMatchObject({ outcome: 'expired', answer: null, points: 0 })
    s = reducer(s, { type: 'RETRY' })
    expect(s.request?.req).toMatchObject({ kind: 'round', index: 1 })
    s = deal(s, 1, T0 + 5000, 2)
    expect(s.hearts).toBe(2)
    expect(s.results[0]).toMatchObject({ heartLost: true, heartsLeft: 2 })
  })

  test('a voided round at zero hearts ends the game instead of dealing a bonus round', () => {
    let s = playing()
    s = reducer(s, { type: 'SKIP', at: T0 + 1000 })
    s = fail(s, 'invalid_token')
    s = reducer(s, { type: 'RETRY' })
    s = fail(s, 'game_over')
    expect(s.phase).toBe('results')
  })

  test('a lost game token cannot go on; END shows results', () => {
    let s = answerRight(playing(), 0, 100)
    s = fail(next(s), 'invalid_token')
    expect(s.phase).toBe('error')
    expect(s.error?.retry).toBeNull()
    s = reducer(s, { type: 'END', today: TODAY })
    expect(s.phase).toBe('results')
  })

  test('time up is ignored while a request is in flight', () => {
    let s = playing()
    const r = s.round!
    s = reducer(s, { type: 'HINT', hint: 'artist', at: T0 })
    expect(reducer(s, { type: 'TIME_UP', roundId: r.id, at: T0 + 999_999 })).toBe(s)
  })
})
