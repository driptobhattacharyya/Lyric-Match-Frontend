import { existsSync } from 'node:fs'
import { resolve } from 'node:path'

export const BACKEND_PORT = 5001
export const FRONTEND_PORT = 4173
export const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`
export const FRONTEND_URL = `http://127.0.0.1:${FRONTEND_PORT}`
export const SECRET_KEY = 'e2e-secret'

const venv = (bin: string) => resolve(import.meta.dirname, '..', 'backend', '.venv', 'bin', bin)

/** Local runs use the backend venv when it exists; CI has the deps on PATH. */
export const GUNICORN = process.env.E2E_GUNICORN ?? (existsSync(venv('gunicorn')) ? venv('gunicorn') : 'gunicorn')
export const PYTHON = process.env.E2E_PYTHON ?? (existsSync(venv('python')) ? venv('python') : 'python')

export const ORACLE_FILE = resolve(import.meta.dirname, '.cache', 'oracle.json')
