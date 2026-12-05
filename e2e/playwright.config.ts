import { defineConfig } from '@playwright/test'
import { resolve } from 'node:path'
import { BACKEND_PORT, BACKEND_URL, FRONTEND_PORT, FRONTEND_URL, GUNICORN, SECRET_KEY } from './env'

const DIST = resolve(import.meta.dirname, '.cache', 'frontend-dist')
const chromium = process.env.PW_CHROMIUM_PATH
// Opt-in: reusing a stale or foreign server on these ports would silently test the wrong code.
const reuse = process.env.E2E_REUSE === '1'

export default defineConfig({
  testDir: './tests',
  globalSetup: './global-setup.ts',
  timeout: 120_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  workers: process.env.CI ? 2 : 3,
  retries: process.env.CI ? 1 : 0,
  forbidOnly: !!process.env.CI,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : [['list']],
  use: {
    baseURL: FRONTEND_URL,
    trace: 'off',
    video: 'off',
    screenshot: 'off',
    launchOptions: chromium ? { executablePath: chromium } : {},
  },
  projects: [
    { name: 'mobile', use: { browserName: 'chromium', viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } },
    { name: 'desktop', use: { browserName: 'chromium', viewport: { width: 1280, height: 800 } } },
  ],
  webServer: [
    {
      // One worker: the fake leaderboard and snippet cache live in process memory.
      command: `${GUNICORN} --bind 127.0.0.1:${BACKEND_PORT} --workers 1 --threads 8 app:app`,
      cwd: '../backend',
      url: `${BACKEND_URL}/healthz`,
      reuseExistingServer: reuse,
      timeout: 60_000,
      env: {
        FAKE_LLM: '1',
        FAKE_DB: '1',
        RATELIMIT_ENABLED: '0',
        SECRET_KEY,
        ALLOWED_ORIGINS: FRONTEND_URL,
      },
    },
    {
      // Built into e2e/.cache (not frontend/dist) so a concurrent dev build can never swap the bundle under the tests.
      // `tsc -b` already runs in the frontend CI job.
      command: `bunx vite build --outDir ${DIST} --emptyOutDir && bunx vite preview --outDir ${DIST} --host 127.0.0.1 --port ${FRONTEND_PORT} --strictPort`,
      cwd: '../frontend',
      url: FRONTEND_URL,
      reuseExistingServer: reuse,
      timeout: 240_000,
      env: { VITE_API_URL: BACKEND_URL },
    },
  ],
})
