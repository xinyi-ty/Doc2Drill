import type { ChatMessageResponse } from '@/types/api'

export interface ChatStreamHandlers {
  onStatus?: (payload: { stage?: string; label: string }) => void
  onToolStart?: (payload: {
    id: string
    round: number
    tool: string
    label: string
    detail?: string
  }) => void
  onToolEnd?: (payload: {
    id: string
    round: number
    tool: string
    ok: boolean
    latency_ms: number
    summary?: string
  }) => void
  onDelta?: (payload: { content: string }) => void
  onClearDraft?: () => void
  onDone?: (payload: ChatMessageResponse) => void
  onError?: (payload: { code?: string; message: string }) => void
}

function dispatchSseFrame(rawFrame: string, handlers: ChatStreamHandlers) {
  const lines = rawFrame.split(/\r?\n/)
  let eventName = 'message'
  const dataLines: string[] = []

  for (const line of lines) {
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart())
    }
  }

  if (dataLines.length === 0) return
  const rawData = dataLines.join('\n')
  let parsed: unknown
  try {
    parsed = JSON.parse(rawData)
  } catch {
    return
  }

  switch (eventName) {
    case 'status':
      handlers.onStatus?.(parsed as { stage?: string; label: string })
      break
    case 'tool_start':
      handlers.onToolStart?.(
        parsed as {
          id: string
          round: number
          tool: string
          label: string
          detail?: string
        }
      )
      break
    case 'tool_end':
      handlers.onToolEnd?.(
        parsed as {
          id: string
          round: number
          tool: string
          ok: boolean
          latency_ms: number
          summary?: string
        }
      )
      break
    case 'delta':
      handlers.onDelta?.(parsed as { content: string })
      break
    case 'clear_draft':
      handlers.onClearDraft?.()
      break
    case 'done':
      handlers.onDone?.(parsed as ChatMessageResponse)
      break
    case 'error':
      handlers.onError?.(parsed as { code?: string; message: string })
      break
  }
}

export async function streamChatMessage({
  conversationId,
  message,
  images = [],
  useWeaknessRecommendation = true,
  signal,
  handlers,
}: {
  conversationId: string
  message: string
  images?: string[]
  useWeaknessRecommendation?: boolean
  signal: AbortSignal
  handlers: ChatStreamHandlers
}): Promise<void> {
  const response = await fetch(
    `/api/conversations/${encodeURIComponent(conversationId)}/chat/stream`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({
        message,
        images,
        use_weakness_recommendation: useWeaknessRecommendation,
      }),
      signal,
    }
  )

  if (!response.ok || !response.body) {
    let errMsg = `请求失败 (${response.status})`
    try {
      const errBody = (await response.json()) as { detail?: string }
      if (errBody?.detail) errMsg = errBody.detail
    } catch {
      // Fall back to status text when body is not JSON.
    }
    throw new Error(errMsg)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\r?\n\r?\n/)
      buffer = frames.pop() ?? ''
      for (const frame of frames) {
        dispatchSseFrame(frame, handlers)
      }
    }
    buffer += decoder.decode()
    if (buffer.trim()) {
      dispatchSseFrame(buffer, handlers)
    }
  } finally {
    reader.releaseLock()
  }
}
