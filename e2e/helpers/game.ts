import { readFileSync } from 'node:fs'
import { expect, type Locator, type Page } from '@playwright/test'
import { ORACLE_FILE } from '../env'

export interface Song {
  id: string
  title: string
  artist: string
  language: string
  pack: string
}

let oracle: Record<string, Omit<Song, 'id'>> | null = null
function lookup(id: string): Song {
  oracle ??= JSON.parse(readFileSync(ORACLE_FILE, 'utf8'))
  const hit = oracle![id]
  if (!hit) throw new Error(`song id ${id} is not in the oracle (SECRET_KEY mismatch?)`)
  return { id, ...hit }
}

export const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
export const uniqueName = () => `E2E ${Math.random().toString(36).slice(2, 9)}`

export const hearts = (page: Page, n: number) => page.getByRole('img', { name: `${n} of 3 hearts left` })
export const feedback = (page: Page) => page.getByRole('region', { name: 'Round result' })
export const nextButton = (page: Page) => page.getByRole('button', { name: /^(Continue|See results)/ })

export async function openApp(page: Page) {
  await page.goto('/')
  await expect(page.getByText('Server ready')).toBeVisible()
  await expect(page.getByRole('button', { name: /^All packs/ })).toBeVisible() // packs loaded
}

export const setMode = (page: Page, mode: 'Easy' | 'Pro') =>
  page.getByRole('radiogroup', { name: 'Mode' }).getByRole('radio', { name: new RegExp(`^${mode}`) }).click()

export async function pickPacks(page: Page, language: string, packs: string[]) {
  await page.getByRole('tab', { name: new RegExp(`^\\s*${language}`) }).click()
  for (const name of packs) {
    const chip = page.getByRole('button', { name: new RegExp(`^${escapeRe(name)}\\s*\\d*$`) })
    await chip.click()
    await expect(chip).toHaveAttribute('aria-pressed', 'true')
  }
}

export async function startGame(page: Page, mode: 'Easy' | 'Pro') {
  await setMode(page, mode)
  await expect(page.getByRole('radio', { name: new RegExp(`^${mode}`) })).toBeChecked()
  await page.getByRole('button', { name: `Play ${mode}` }).click()
}

/** Wait for a fresh round (different from `previous`) and identify its song through the oracle. */
export async function currentSong(page: Page, previous?: Song): Promise<Song> {
  const lyrics = page.getByLabel('Lyric snippet')
  let id = ''
  await expect
    .poll(
      async () => {
        const text = (await lyrics.last().textContent({ timeout: 1000 }).catch(() => null)) ?? ''
        id = /([0-9a-f]{12})/.exec(text)?.[1] ?? ''
        return id !== '' && id !== previous?.id
      },
      { message: 'a new round should load', timeout: 20_000 },
    )
    .toBe(true)
  return lookup(id)
}

/** An answer option in Easy mode (its accessible name is the title, plus a suffix once judged). */
export const choice = (page: Page, title: string): Locator =>
  page.getByRole('list').getByRole('button', { name: new RegExp(`^${escapeRe(title)}( ?, your pick, wrong| ?, correct answer)?$`) })

export async function wrongChoice(page: Page, song: Song): Promise<Locator> {
  const buttons = page.getByRole('list').getByRole('button')
  await expect(buttons).toHaveCount(4)
  const names = await buttons.evaluateAll((els) => els.map((e) => (e.textContent ?? '').replace(/^\d/, '').trim()))
  const idx = names.findIndex((n) => n !== song.title)
  return buttons.nth(idx)
}

/** The skip button (Easy and Pro): costs a heart. */
export const skipButton = (page: Page) => page.getByRole('button', { name: /^Skip/ })

export async function proceed(page: Page) {
  const btn = nextButton(page)
  await expect(btn).toBeVisible()
  const last = /^See results/.test((await btn.textContent()) ?? '')
  await btn.click()
  return last
}

export const guessBox = (page: Page) => page.getByRole('textbox', { name: 'Type the song title' })

export async function guess(page: Page, text: string) {
  await guessBox(page).fill(text)
  await page.getByRole('button', { name: 'Check' }).click()
}

export async function submitName(page: Page, name: string) {
  await page.getByRole('textbox', { name: 'Your name' }).fill(name)
  const posted = page.waitForResponse((r) => r.url().endsWith('/api/scores') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Post' }).click()
  return posted
}

/** The score on the results screen (screen-reader text next to the animated counter). */
export async function resultsScore(page: Page): Promise<number> {
  const el = page.locator('.sr-only', { hasText: /^\d+ points$/ })
  // A level-up interstitial can sit in front of the results (first games earn a lot of XP).
  const levelUp = page.getByRole('heading', { name: 'Level up!' })
  await levelUp.or(el).first().waitFor()
  if (await levelUp.isVisible()) await page.getByRole('button', { name: 'See results' }).click()
  await expect(el).toHaveCount(1)
  return Number((await el.textContent())!.replace(/\D/g, ''))
}
