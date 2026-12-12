import { afterEach, describe, expect, mock, test } from 'bun:test'
import worker from './index'
import { CLIENT_IP_HEADER, SECRET_HEADER, isApiPath, type Env } from './proxy'

const realFetch = globalThis.fetch

interface Seen {
  url: string
  init: RequestInit
}

function stubFetch(respond: () => Response | Promise<Response>): Seen[] {
  const seen: Seen[] = []
  globalThis.fetch = mock(async (input: RequestInfo | URL, init?: RequestInit) => {
    seen.push({ url: String(input), init: init ?? {} })
    return respond()
  }) as unknown as typeof fetch
  return seen
}

function makeEnv(extra: Partial<Env> = {}): Env {
  return {
    ASSETS: { fetch: async () => new Response('asset', { status: 200 }) },
    API_ORIGIN: 'https://api.example.com/',
    ...extra,
  }
}

afterEach(() => {
  globalThis.fetch = realFetch
})

describe('routing', () => {
  test('API paths are proxied, everything else is an asset', () => {
    expect(isApiPath('/healthz')).toBe(true)
    expect(isApiPath('/api/rounds')).toBe(true)
    expect(isApiPath('/api/leaderboard')).toBe(true)
    expect(isApiPath('/')).toBe(false)
    expect(isApiPath('/apix')).toBe(false)
    expect(isApiPath('/assets/app.js')).toBe(false)
  })

  test('non-API requests go to the asset binding', async () => {
    const seen = stubFetch(() => new Response('{}'))
    const res = await worker.fetch(new Request('https://site.example/play'), makeEnv())
    expect(await res.text()).toBe('asset')
    expect(seen).toHaveLength(0)
  })
})

describe('proxy', () => {
  test('forwards method, path, query, body and allowed headers only', async () => {
    const seen = stubFetch(() => new Response('{"ok":true}', { status: 201, headers: { 'Content-Type': 'application/json', 'Access-Control-Allow-Origin': '*' } }))
    const req = new Request('https://site.example/api/leaderboard?mode=type&period=week', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Origin: 'https://site.example',
        Cookie: 'a=b',
        'CF-Connecting-IP': '203.0.113.9',
        [CLIENT_IP_HEADER]: '1.2.3.4',
        [SECRET_HEADER]: 'forged',
      },
      body: '{"x":1}',
    })
    const res = await worker.fetch(req, makeEnv())
    expect(seen).toHaveLength(1)
    expect(seen[0].url).toBe('https://api.example.com/api/leaderboard?mode=type&period=week')
    expect(seen[0].init.method).toBe('POST')
    expect(seen[0].init.cache).toBe('no-store')
    expect(await new Response(seen[0].init.body).text()).toBe('{"x":1}')
    const h = new Headers(seen[0].init.headers)
    expect(h.get('content-type')).toBe('application/json')
    expect(h.get('origin')).toBe('https://site.example')
    expect(h.get('cookie')).toBeNull()
    // No secret configured: no trust headers, and client-sent ones are dropped.
    expect(h.get(CLIENT_IP_HEADER)).toBeNull()
    expect(h.get(SECRET_HEADER)).toBeNull()

    expect(res.status).toBe(201)
    expect(await res.json()).toEqual({ ok: true })
    expect(res.headers.get('cache-control')).toBe('no-store')
    expect(res.headers.get('access-control-allow-origin')).toBeNull()
  })

  test('with a secret, sends the visitor IP from CF-Connecting-IP plus the secret', async () => {
    const seen = stubFetch(() => new Response('{"status":"ok"}'))
    const req = new Request('https://site.example/healthz', {
      headers: { 'CF-Connecting-IP': '203.0.113.9', [CLIENT_IP_HEADER]: '1.2.3.4' },
    })
    await worker.fetch(req, makeEnv({ PROXY_SHARED_SECRET: 's3cret' }))
    const h = new Headers(seen[0].init.headers)
    expect(seen[0].init.method).toBe('GET')
    expect(seen[0].init.body).toBeUndefined()
    expect(h.get(CLIENT_IP_HEADER)).toBe('203.0.113.9')
    expect(h.get(SECRET_HEADER)).toBe('s3cret')
  })

  test('upstream 5xx passes through so the warm-up loop retries', async () => {
    stubFetch(() => new Response('bad gateway', { status: 503 }))
    const res = await worker.fetch(new Request('https://site.example/healthz'), makeEnv())
    expect(res.status).toBe(503)
  })

  test('a dropped upstream connection becomes a 502 JSON error', async () => {
    stubFetch(() => {
      throw new TypeError('connection reset')
    })
    const res = await worker.fetch(new Request('https://site.example/api/meta'), makeEnv())
    expect(res.status).toBe(502)
    expect(res.headers.get('cache-control')).toBe('no-store')
    expect((await res.json()).error.code).toBe('internal_error')
  })
})
