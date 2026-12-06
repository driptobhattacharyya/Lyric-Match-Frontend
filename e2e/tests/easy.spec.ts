import { test, expect } from '../helpers/fixtures'
import {
  choice, currentSong, feedback, hearts, openApp, pickPacks, proceed, resultsScore,
  startGame, submitName, uniqueName, wrongChoice,
} from '../helpers/game'

test('easy: full game with hints, a wrong pick that costs a heart, results match the server score and the leaderboard', async ({ page }) => {
  const name = uniqueName()
  await openApp(page)
  await pickPacks(page, 'English', ['Pop: 2000s', 'Classic Rock'])
  await expect(page.getByText(/^2 packs/)).toBeVisible()
  await startGame(page, 'Easy')

  let song = await currentSong(page)
  expect(['pop-2000s', 'rock-classic']).toContain(song.pack.replace(/^en-/, ''))
  expect(song.language).toBe('en')

  // Round 1: both hint kinds, then the right answer.
  const mask = page.getByRole('img', { name: /^Title/ })
  const before = await mask.getAttribute('aria-label')
  await page.getByRole('button', { name: /^Letters 0\/3/ }).click()
  await expect(page.getByRole('button', { name: /^Letters 1\/3/ })).toBeVisible()
  await expect(mask).not.toHaveAttribute('aria-label', before!)
  await page.getByRole('button', { name: /^Artist/ }).click()
  await expect(page.getByRole('group', { name: /^Hints/ })).toContainText(`Artist: ${song.artist}`)
  await choice(page, song.title).click()
  await expect(feedback(page)).toContainText(song.title)
  await expect(feedback(page)).toContainText(/− \d+ hints/)
  await expect(feedback(page)).toContainText(/\+\d+ pts/)
  expect(await proceed(page)).toBe(false)

  // Round 2: one pick per round in Easy. A wrong pick closes the round, reveals the answer and costs a heart.
  song = await currentSong(page, song)
  await expect(hearts(page, 3)).toBeVisible()
  const wrong = await wrongChoice(page, song)
  await wrong.click()
  await expect(wrong).toHaveAccessibleName(/, your pick, wrong$/)
  await expect(hearts(page, 2)).toBeVisible()
  await expect(feedback(page)).toContainText('Not this time!')
  await expect(feedback(page)).toContainText(song.title)
  await expect(choice(page, song.title)).toHaveAccessibleName(/, correct answer$/)
  let last = await proceed(page)

  // Remaining rounds: all correct.
  while (!last) {
    song = await currentSong(page, song)
    await choice(page, song.title).click()
    await expect(feedback(page)).toContainText(song.title)
    last = await proceed(page)
  }

  const screenScore = await resultsScore(page)
  expect(screenScore).toBeGreaterThan(0)

  const res = await submitName(page, name)
  expect(res.status()).toBe(200)
  const body = await res.json()
  expect(body.score).toBe(screenScore)
  expect(body.correct).toBe(7)
  expect(body.rounds).toBe(8)
  await expect(page.getByText(`Verified: ${body.score.toLocaleString('en-US')} pts · 7/8 correct`)).toBeVisible()
  await expect(page.getByText(`You’re #${body.rank} on the board!`)).toBeVisible()

  await page.getByRole('button', { name: 'View' }).click()
  const own = page.locator('li[aria-current="true"]')
  await expect(own).toHaveCount(1)
  await expect(own).toContainText(name)
  await expect(own).toContainText('You')
  await expect(own).toContainText(body.score.toLocaleString('en-US'))
  await page.getByRole('button', { name: 'Close leaderboard' }).click()
})
