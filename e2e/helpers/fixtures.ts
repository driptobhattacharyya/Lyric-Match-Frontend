import { test as base, expect } from '@playwright/test'

/**
 * Collects console errors, uncaught page errors, failed requests and HTTP >= 400
 * responses for every test and fails the test if any remain at the end.
 * Tests that provoke failures on purpose declare them with `expectNoise(/regex/)`.
 * Requests cancelled by the page itself (net::ERR_ABORTED, e.g. an AbortController) are not failures.
 */
export const test = base.extend<{ expectNoise: (...patterns: RegExp[]) => void; noiseGuard: void }>({
  expectNoise: async ({}, use, testInfo) => {
    const patterns: RegExp[] = []
    ;(testInfo as unknown as { noise: RegExp[] }).noise = patterns
    await use((...p) => void patterns.push(...p))
  },
  noiseGuard: [
    async ({ page, expectNoise: _ }, use, testInfo) => {
      const seen: string[] = []
      page.on('console', (m) => {
        if (m.type() === 'error') seen.push(`console.error: ${m.text()} (${m.location().url})`)
      })
      page.on('pageerror', (e) => seen.push(`pageerror: ${e.message}`))
      page.on('requestfailed', (r) => {
        const why = r.failure()?.errorText ?? 'unknown'
        if (why !== 'net::ERR_ABORTED') seen.push(`requestfailed: ${r.method()} ${r.url()} ${why}`)
      })
      page.on('response', (r) => {
        if (r.status() >= 400) seen.push(`http ${r.status()}: ${r.request().method()} ${r.url()}`)
      })
      await use()
      const allowed = (testInfo as unknown as { noise: RegExp[] }).noise
      const unexpected = seen.filter((s) => !allowed.some((re) => re.test(s)))
      expect(unexpected, 'unexpected console errors / failed requests').toEqual([])
    },
    { auto: true },
  ],
})

export { expect }
