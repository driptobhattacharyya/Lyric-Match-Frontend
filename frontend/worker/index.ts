/**
 * Lyric Match Worker: serves the built SPA from static assets and proxies the
 * API to the Flask backend on Render, so the browser only ever talks to this
 * site's own origin (third-party requests to onrender.com get blocked by some
 * content blockers and security software).
 *
 * Only the paths listed in `assets.run_worker_first` (wrangler.jsonc) reach this
 * script; everything else is served by the asset handler with SPA fallback.
 * The main module may only export handlers, so the proxy lives in proxy.ts.
 */
import { isApiPath, proxy, type Env } from './proxy'

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url)
    if (isApiPath(url.pathname)) return proxy(request, env)
    return env.ASSETS.fetch(request)
  },
}
