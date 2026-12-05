import { test, expect } from '../helpers/fixtures'
import { currentSong, feedback, hearts, openApp, startGame } from '../helpers/game'

test('time up: letting the real round timer run out reveals the answer and costs a heart', async ({ page }) => {
  await openApp(page)
  await startGame(page, 'Easy')
  const song = await currentSong(page)
  await expect(hearts(page, 3)).toBeVisible()
  // The easy-mode timer is 20 s of real time; nothing to do but wait for it.
  await expect(feedback(page)).toContainText("Time's up!", { timeout: 40_000 })
  await expect(feedback(page)).toContainText(song.title)
  await expect(hearts(page, 2)).toBeVisible()

  await page.getByRole('button', { name: 'Quit game' }).click()
  await page.getByRole('button', { name: 'Quit', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Play Easy' })).toBeVisible()
})
