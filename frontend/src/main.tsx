import { LazyMotion, MotionConfig } from 'motion/react'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { ErrorBoundary } from './components/ErrorBoundary'
import './index.css'

const RELOAD_FLAG = 'lyric-match:chunk-reload'

/**
 * A lazy chunk that fails to load (an old tab after a redeploy: the hashed file is gone) would
 * leave every animated element at its hidden initial state. Reload once to pick up the new build.
 */
function reloadOnce(): boolean {
  try {
    if (window.sessionStorage.getItem(RELOAD_FLAG)) return false
    window.sessionStorage.setItem(RELOAD_FLAG, '1')
  } catch {
    return false
  }
  window.location.reload()
  return true
}

window.addEventListener('vite:preloadError', (e) => {
  if (reloadOnce()) e.preventDefault()
})
window.setTimeout(() => {
  try {
    window.sessionStorage.removeItem(RELOAD_FLAG)
  } catch {
    // ignore
  }
}, 10_000)

// If the animation features cannot load at all, fall back to the bundled minimal set so content stays visible.
const loadFeatures = () =>
  import('./lib/motionFeatures')
    .then((mod) => mod.default)
    .catch((err: unknown) => {
      reloadOnce()
      throw err
    })

const root = document.getElementById('root')
if (!root) throw new Error('Missing #root element')

createRoot(root).render(
  <StrictMode>
    <ErrorBoundary>
      <LazyMotion features={loadFeatures} strict>
        <MotionConfig reducedMotion="user">
          <App />
        </MotionConfig>
      </LazyMotion>
    </ErrorBoundary>
  </StrictMode>,
)
