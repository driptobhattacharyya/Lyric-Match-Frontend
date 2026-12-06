import { describe, expect, test } from 'bun:test'
import { cleanName, parseMeta, validateName } from './api'

describe('name rule (mirrors backend clean_name)', () => {
  test('trims and collapses whitespace like the server', () => {
    expect(cleanName('  Dripto   the  Great ')).toBe('Dripto the Great')
    expect(validateName('  a' + ' '.repeat(10) + 'b  ')).toBeNull()
  })

  test('accepts ASCII letters, digits, space, _ - .', () => {
    expect(validateName('Dripto_99 -.x')).toBeNull()
  })

  test('rejects what the server rejects', () => {
    expect(validateName('   ')).not.toBeNull()
    expect(validateName('x'.repeat(21))).not.toBeNull()
    expect(validateName('Rāhul')).not.toBeNull()
    expect(validateName('राहुल')).not.toBeNull()
    expect(validateName('bob!')).not.toBeNull()
  })
})

describe('parseMeta (also guards the localStorage cache)', () => {
  test('rejects shapes that would crash the UI', () => {
    expect(parseMeta(null)).toBeNull()
    expect(parseMeta('x')).toBeNull()
    expect(parseMeta({ roundsPerGame: 8 })).toBeNull()
  })

  test('drops malformed languages and packs, fills defaults', () => {
    const m = parseMeta({ languages: [{ id: 'en', name: 'English' }, null, { id: 'hi', name: 'Hindi', packs: [{ id: 'p', name: 'P' }, 3] }], roundsPerGame: 8 })
    expect(m).toEqual({
      languages: [{ id: 'hi', name: 'Hindi', packs: [{ id: 'p', name: 'P', count: 0 }] }],
      leaderboard: false,
      roundsPerGame: 8,
      roundSeconds: { type: 45, choice: 20 },
    })
  })
})
