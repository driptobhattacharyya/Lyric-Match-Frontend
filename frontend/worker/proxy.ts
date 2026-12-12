/**
 * API proxy used by the Worker entry point (index.ts). Kept in its own module
 * because a Worker's main module may only export handlers.
 */

export interface Env {
  ASSETS: { fetch(request: Request): Promise<Response> }
  /** Backend origin, e.g. https://lyric-match-api-rt8s.onrender.com (wrangler.jsonc `vars`). */
  API_ORIGIN: string
  /** Optional Worker secret shared with the backend; when unset no trust header is sent. */
  PROXY_SHARED_SECRET?: string
}

/** Header carrying the visitor's IP to the backend (trusted only with a matching secret). */
export const CLIENT_IP_HEADER = 'X-Proxy-Client-IP'
/** Header carrying the shared secret that lets the backend trust CLIENT_IP_HEADER. */
export const SECRET_HEADER = 'X-Proxy-Secret'

/** Request headers passed through to the backend; everything else is dropped. */
const FORWARDED_REQUEST_HEADERS = ['accept', 'content-type', 'origin']

export function isApiPath(pathname: string): boolean {
  return pathname === '/healthz' || pathname.startsWith('/api/')
}

function errorResponse(status: number, message: string): Response {
  return Response.json(
    { error: { code: 'internal_error', message } },
    { status, headers: { 'Cache-Control': 'no-store' } },
  )
}

export async function proxy(request: Request, env: Env): Promise<Response> {
  const origin = (env.API_ORIGIN || '').replace(/\/+$/, '')
  if (!origin) return errorResponse(500, 'API origin is not configured.')

  const url = new URL(request.url)
  const target = `${origin}${url.pathname}${url.search}`

  const headers = new Headers()
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name)
    if (value !== null) headers.set(name, value)
  }
  // Only vouch for the client IP when a secret is configured; the backend
  // ignores the IP header unless the secret matches.
  const secret = env.PROXY_SHARED_SECRET
  const clientIp = request.headers.get('CF-Connecting-IP')
  if (secret && clientIp) {
    headers.set(CLIENT_IP_HEADER, clientIp)
    headers.set(SECRET_HEADER, secret)
  }

  const hasBody = request.method !== 'GET' && request.method !== 'HEAD'
  let upstream: Response
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? request.body : undefined,
      redirect: 'manual',
      cache: 'no-store',
    })
  } catch {
    // Render drops connections while a free instance boots; 502 lets the
    // frontend's warm-up loop retry.
    return errorResponse(502, 'The game server is waking up. Try again in a moment.')
  }

  const out = new Headers(upstream.headers)
  out.set('Cache-Control', 'no-store')
  // The browser sees a same-origin response; upstream CORS headers are irrelevant.
  for (const name of [...out.keys()]) {
    if (name.startsWith('access-control-')) out.delete(name)
  }
  return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: out })
}
