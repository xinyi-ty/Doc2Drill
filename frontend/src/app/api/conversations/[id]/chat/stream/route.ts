import { NextRequest } from 'next/server'

export const runtime = 'nodejs'
export const dynamic = 'force-dynamic'

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ id: string }> }
) {
  const { id } = await context.params
  const backendBase =
    process.env.DOC2DRILL_BACKEND_URL ?? 'http://127.0.0.1:8000'
  const targetUrl = `${backendBase}/api/conversations/${encodeURIComponent(id)}/chat/stream`

  const bodyText = await request.text()
  const upstream = await fetch(targetUrl, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: bodyText,
    signal: request.signal,
    cache: 'no-store',
  })

  if (!upstream.ok || !upstream.body) {
    const errText = await upstream.text().catch(() => '流式请求失败')
    return new Response(errText, {
      status: upstream.status,
      headers: {
        'Content-Type':
          upstream.headers.get('Content-Type') ?? 'application/json',
      },
    })
  }

  return new Response(upstream.body, {
    status: 200,
    headers: {
      'Content-Type': 'text/event-stream; charset=utf-8',
      'Cache-Control': 'no-cache, no-transform',
      Connection: 'keep-alive',
      'X-Accel-Buffering': 'no',
    },
  })
}
