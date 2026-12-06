import { Component, type ErrorInfo, type ReactNode } from 'react'
import { KEYS } from '../lib/storage'

interface State {
  failed: boolean
}

/**
 * Last line of defence against a render crash (for example a cache written by an older app
 * version). Drops the cached server data, which is refetched on load, and offers a reload
 * instead of a blank page. Player progress is kept.
 */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('Lyric Match crashed', error, info.componentStack)
    try {
      window.localStorage.removeItem(KEYS.meta)
    } catch {
      // Storage unavailable: nothing to clear.
    }
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <main className="mx-auto flex min-h-dvh max-w-md flex-col items-center justify-center gap-4 px-4 text-center">
        <h1 className="font-display text-3xl font-bold">Something hit a wrong note</h1>
        <p className="text-mist">The app ran into a problem. Your progress is saved.</p>
        <button type="button" className="btn-chunk btn-sun" onClick={() => window.location.reload()}>
          Reload
        </button>
      </main>
    )
  }
}
