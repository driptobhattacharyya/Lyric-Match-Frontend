import { test, expect } from '../helpers/fixtures'
import { BACKEND_URL } from '../env'
import {
  choice, currentSong, feedback, openApp, proceed, skipButton, startGame, submitName, uniqueName,
} from '../helpers/game'

const CORS = { 'access-control-allow-origin': 'http://127.0.0.1:4173' }

test('duplicate_game: resubmitting the same game through the API returns 409', async ({ page, request, expectNoise }) => {
  expectNoise(/http 409/)
  await openApp(page)
  await startGame(page, 'Easy')
  const song = await currentSong(page)
  await choice(page, song.title).click()
  await proceed(page) // one correct round, then quit through three skips
  for (let i = 0; i < 3; i++) {
    await currentSong(page, i === 0 ? song : undefined)
    await skipButton(page).click()
    if (await proceed(page)) break
  }

  const first = await submitName(page, uniqueName())
  expect(first.status()).toBe(200)
  const payload = first.request().postDataJSON()
  expect(typeof payload.gameToken).toBe('string')
  expect(payload.receipts).toBeUndefined()

  const again = await request.post(`${BACKEND_URL}/api/scores`, {
    data: { ...payload, name: uniqueName() },
    headers: { origin: 'http://127.0.0.1:4173' },
  })
  expect(again.status()).toBe(409)
  expect((await again.json()).error.code).toBe('duplicate_game')
})

test('backend unreachable: error panel, warming screen, then recovery once requests work again', async ({ page, expectNoise }) => {
  expectNoise(/ERR_FAILED|Failed to load resource/)
  await openApp(page)

  const fail = (route: { abort: () => Promise<void> }) => route.abort()
  await page.route('**/healthz', fail)
  await page.route('**/api/**', fail)

  await startGame(page, 'Easy')
  const panel = page.getByRole('alert')
  await expect(panel).toContainText('Lost the signal')
  await expect(panel).toContainText('Cannot reach the server')

  // Retrying while still down shows the warming screen (health checks keep failing).
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByRole('heading', { name: 'Tuning up…' })).toBeVisible()

  await page.unroute('**/healthz', fail)
  await page.unroute('**/api/**', fail)

  // The next health check (every ~2 s) succeeds and the game resumes on its own.
  const song = await currentSong(page)
  await choice(page, song.title).click()
  await expect(feedback(page)).toContainText(song.title)
})

test('slow start: healthz failing at load shows the waking-up pill, then the app turns ready', async ({ page, expectNoise }) => {
  expectNoise(/503|Failed to load resource/)
  const unavailable = (route: { fulfill: (o: object) => Promise<void> }) =>
    route.fulfill({ status: 503, headers: CORS, contentType: 'application/json', body: '{"error":{"code":"internal_error","message":"booting"}}' })
  await page.route('**/healthz', unavailable)
  await page.goto('/')
  await expect(page.getByText(/Waking up the server/)).toBeVisible()
  await page.unroute('**/healthz', unavailable)
  await expect(page.getByText('Server ready')).toBeVisible({ timeout: 15_000 })
})

test('rate limiting: a 429 envelope shows the slow-down panel and Try again recovers', async ({ page, expectNoise }) => {
  expectNoise(/429|Failed to load resource/)
  await openApp(page)
  const limited = (route: { fulfill: (o: object) => Promise<void> }) =>
    route.fulfill({
      status: 429,
      headers: { ...CORS, 'retry-after': '3' },
      contentType: 'application/json',
      body: JSON.stringify({ error: { code: 'rate_limited', message: 'Too many requests. Please slow down.' } }),
    })
  await page.route('**/api/rounds', limited)
  await startGame(page, 'Easy')
  const panel = page.getByRole('alert')
  await expect(panel).toContainText('Slow down a beat')
  await expect(panel).toContainText('Whoa, too fast!')

  await page.unroute('**/api/rounds', limited)
  await page.getByRole('button', { name: 'Try again' }).click()
  const song = await currentSong(page)
  await choice(page, song.title).click()
  await expect(feedback(page)).toContainText(song.title)
})
