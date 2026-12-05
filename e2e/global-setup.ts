import { execFileSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { ORACLE_FILE, PYTHON, SECRET_KEY } from './env'

/** Build the songId -> {title, artist} map once; tests read it from disk. */
export default function globalSetup() {
  const out = execFileSync(PYTHON, [resolve(import.meta.dirname, 'helpers', 'oracle.py')], {
    env: { ...process.env, SECRET_KEY },
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
  })
  const map = JSON.parse(out)
  if (Object.keys(map).length < 100) throw new Error('oracle looks empty')
  mkdirSync(dirname(ORACLE_FILE), { recursive: true })
  writeFileSync(ORACLE_FILE, out)
}
