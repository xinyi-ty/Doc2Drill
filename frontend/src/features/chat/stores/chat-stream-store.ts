import type { QueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { create } from 'zustand'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import type {
  ChatMessageResponse,
  ConversationDetail,
  ToolTraceStep,
} from '@/types/api'
import { streamChatMessage } from '../api/chat-stream'

export interface ActiveChatStream {
  tempUserMsgId: string
  userContent: string
  userImages: string[]
  createdAt: string
  statusLabel: string | null
  steps: ToolTraceStep[]
  streamingContent: string
  abortController: AbortController
}

interface StartStreamParams {
  conversationId: string
  message: string
  images?: string[]
  useWeaknessRecommendation?: boolean
  queryClient: QueryClient
  onErrorRestore?: () => void
}

interface ChatStreamState {
  streams: Record<string, ActiveChatStream>
  startStream: (params: StartStreamParams) => Promise<void>
  abortStream: (conversationId: string) => void
}

function mergeDoneIntoCache(
  queryClient: QueryClient,
  conversationId: string,
  data: ChatMessageResponse
) {
  const detailKey = QUERY_KEYS.conversationDetail(conversationId)
  queryClient.setQueryData<ConversationDetail>(detailKey, (old) => {
    if (!old) return old
    const existingIds = new Set(old.messages.map((m) => m.id))
    const nextMessages = [...old.messages]
    if (!existingIds.has(data.user_message.id)) {
      nextMessages.push(data.user_message)
    }
    if (!existingIds.has(data.assistant_message.id)) {
      nextMessages.push(data.assistant_message)
    }
    const nextQuizSets = data.quiz_set
      ? [
          ...old.quiz_sets.filter((qs) => qs.id !== data.quiz_set!.id),
          data.quiz_set,
        ]
      : old.quiz_sets
    return {
      ...old,
      conversation: {
        ...old.conversation,
        planning_status: data.planning_status,
      },
      modules: data.modules,
      documents: data.documents,
      reference_profile: data.reference_profile,
      context_usage: data.context_usage ?? old.context_usage,
      messages: nextMessages,
      quiz_sets: nextQuizSets,
    }
  })
}

export const useChatStreamStore = create<ChatStreamState>((set, get) => ({
  streams: {},

  abortStream: (conversationId) => {
    const active = get().streams[conversationId]
    if (active) {
      active.abortController.abort()
    }
  },

  startStream: async ({
    conversationId,
    message,
    images = [],
    useWeaknessRecommendation = true,
    queryClient,
    onErrorRestore,
  }) => {
    if (get().streams[conversationId]) return

    const abortController = new AbortController()
    const tempUserMsgId = `stream-user-${Date.now()}`
    set((state) => ({
      streams: {
        ...state.streams,
        [conversationId]: {
          tempUserMsgId,
          userContent: message,
          userImages: images,
          createdAt: new Date().toISOString(),
          statusLabel: null,
          steps: [],
          streamingContent: '',
          abortController,
        },
      },
    }))

    let bufferedText = ''
    let rafId: number | null = null
    let receivedDone = false
    let streamError: string | null = null

    const clearStream = () => {
      if (rafId !== null) {
        cancelAnimationFrame(rafId)
        rafId = null
      }
      set((state) => {
        const next = { ...state.streams }
        delete next[conversationId]
        return { streams: next }
      })
    }

    const flushDelta = () => {
      rafId = null
      const textSnapshot = bufferedText
      set((state) => {
        const cur = state.streams[conversationId]
        if (!cur) return state
        return {
          streams: {
            ...state.streams,
            [conversationId]: {
              ...cur,
              statusLabel: null,
              streamingContent: textSnapshot,
            },
          },
        }
      })
    }

    try {
      await streamChatMessage({
        conversationId,
        message,
        images,
        useWeaknessRecommendation,
        signal: abortController.signal,
        handlers: {
          onStatus: ({ label }) => {
            set((state) => {
              const cur = state.streams[conversationId]
              if (!cur) return state
              return {
                streams: {
                  ...state.streams,
                  [conversationId]: { ...cur, statusLabel: label },
                },
              }
            })
          },
          onToolStart: (payload) => {
            set((state) => {
              const cur = state.streams[conversationId]
              if (!cur) return state
              return {
                streams: {
                  ...state.streams,
                  [conversationId]: {
                    ...cur,
                    statusLabel: null,
                    steps: [
                      ...cur.steps,
                      {
                        id: payload.id,
                        tool: payload.tool,
                        label: payload.label,
                        detail: payload.detail ?? '',
                        status: 'running',
                      },
                    ],
                  },
                },
              }
            })
          },
          onToolEnd: (payload) => {
            set((state) => {
              const cur = state.streams[conversationId]
              if (!cur) return state
              const nextSteps = cur.steps.map((s) =>
                s.id === payload.id
                  ? {
                      ...s,
                      ok: payload.ok,
                      latency_ms: payload.latency_ms,
                      summary: payload.summary ?? '',
                      status: (payload.ok ? 'done' : 'error') as
                        | 'done'
                        | 'error',
                    }
                  : s
              )
              return {
                streams: {
                  ...state.streams,
                  [conversationId]: { ...cur, steps: nextSteps },
                },
              }
            })
          },
          onDelta: ({ content }) => {
            bufferedText += content
            if (rafId === null) {
              rafId = requestAnimationFrame(flushDelta)
            }
          },
          onClearDraft: () => {
            bufferedText = ''
            if (rafId !== null) {
              cancelAnimationFrame(rafId)
              rafId = null
            }
            set((state) => {
              const cur = state.streams[conversationId]
              if (!cur) return state
              return {
                streams: {
                  ...state.streams,
                  [conversationId]: { ...cur, streamingContent: '' },
                },
              }
            })
          },
          onDone: (data) => {
            receivedDone = true
            if (data.context_usage?.compacted_this_turn) {
              toast.info('对话达到上下文阈值，已自动压缩早期历史')
            }
            mergeDoneIntoCache(queryClient, conversationId, data)
            clearStream()
            queryClient.invalidateQueries({
              queryKey: QUERY_KEYS.conversationDetail(conversationId),
            })
            queryClient.invalidateQueries({
              queryKey: QUERY_KEYS.conversations,
            })
          },
          onError: ({ message: errMessage }) => {
            streamError = errMessage || '发送消息失败'
          },
        },
      })

      if (streamError) {
        throw new Error(streamError)
      }
      if (!receivedDone) {
        clearStream()
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
    } catch (err: unknown) {
      clearStream()
      if (err instanceof DOMException && err.name === 'AbortError') {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversations,
        })
        return
      }
      const msg = err instanceof Error && err.message ? err.message : '发送消息失败'
      toast.error(msg)
      if (!bufferedText) {
        onErrorRestore?.()
      }
    }
  },
}))
