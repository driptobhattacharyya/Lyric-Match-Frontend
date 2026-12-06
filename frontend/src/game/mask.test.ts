import { describe, expect, test } from 'bun:test'
import { maskLabel } from './mask'

describe('maskLabel', () => {
  test('counts letters per word', () => {
    expect(maskLabel('_____ __ ___')).toBe('Title, 3 words: 5, 2 and 3 letters')
    expect(maskLabel('____')).toBe('Title, 1 word: 4 letters')
    expect(maskLabel("___'_ ___")).toBe('Title, 2 words: 4 and 3 letters')
  })
  test('mentions revealed letters', () => {
    expect(maskLabel('S____ I_')).toBe('Title, 2 words: 5 and 2 letters; revealed: S···· I·')
  })
})
