import { test, expect } from '../helpers/fixtures'
import {
  currentSong, feedback, guess, guessBox, hearts, openApp, pickPacks, proceed, resultsScore, skipButton, startGame,
} from '../helpers/game'

test('pro: lenient typing, romanised Hindi variants, three tries per round, skips, losing every heart ends the game', async ({ page }) => {
  await openApp(page)
  await pickPacks(page, 'Hindi', ['All Hindi'])
  await startGame(page, 'Pro')

  // Round 1: different casing and stray punctuation.
  let song = await currentSong(page)
  expect(song.language).toBe('hi')
  await expect(guessBox(page)).toBeEditable()
  await guess(page, `  ${song.title.toUpperCase()}!!  `)
  await expect(feedback(page)).toContainText(song.title)
  await expect(feedback(page)).toContainText(/\+\d+ pts/)
  await proceed(page)

  // Round 2: doubled letters ("Naa", "Pyaar"): an accepted romanisation variant, not the exact title.
  song = await currentSong(page, song)
  const variant = song.title.replace(/[abcdgklmnrstvyj]/gi, (c) => c + c)
  expect(variant).not.toBe(song.title)
  await guess(page, variant)
  await expect(feedback(page)).toContainText(song.title)
  await expect(feedback(page)).toContainText(/\+\d+ pts/)
  await proceed(page)

  // Round 3: skip (-1 heart).
  song = await currentSong(page, song)
  await skipButton(page).click()
  await expect(feedback(page)).toContainText('Skipped')
  await expect(feedback(page)).toContainText(song.title)
  await expect(hearts(page, 2)).toBeVisible()
  await proceed(page)

  // Round 4: wrong guesses use up the three tries; only the last one costs a heart.
  song = await currentSong(page, song)
  await guess(page, 'zzzzzz qqqqqq')
  await expect(page.getByText('2 tries left.')).toBeVisible()
  await expect(page.getByRole('img', { name: '2 of 3 tries left' })).toBeVisible()
  await expect(hearts(page, 2)).toBeVisible()
  await guess(page, 'xxxxxx wwwwww')
  await expect(page.getByText('Last try!')).toBeVisible()
  await expect(hearts(page, 2)).toBeVisible()
  await guess(page, 'vvvvvv kkkkkk')
  await expect(feedback(page)).toContainText('Not this time!')
  await expect(feedback(page)).toContainText(song.title)
  await expect(feedback(page)).toContainText('−1 heart')
  await expect(hearts(page, 1)).toBeVisible()
  expect(await proceed(page)).toBe(false)

  // Round 5: skipping with one heart left ends the game.
  song = await currentSong(page, song)
  await skipButton(page).click()
  await expect(hearts(page, 0)).toBeVisible()
  await expect(feedback(page)).toContainText('no hearts left')
  expect(await proceed(page)).toBe(true)

  expect(await resultsScore(page)).toBeGreaterThan(0)
})
