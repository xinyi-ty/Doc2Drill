import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { getApiErrorMessage } from '@/lib/api/client'
import {
  chatApi,
  conversationsApi,
  quizSetsApi,
  settingsApi,
} from '@/lib/api/endpoints'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import type { DocumentRole } from '@/lib/types/api'

export function useSettings() {
  return useQuery({
    queryKey: QUERY_KEYS.settings,
    queryFn: settingsApi.get,
  })
}

export function useConversations() {
  return useQuery({
    queryKey: QUERY_KEYS.conversations,
    queryFn: conversationsApi.list,
  })
}

export function useConversationDetail(conversationId: string | null) {
  return useQuery({
    queryKey: QUERY_KEYS.conversationDetail(conversationId ?? ''),
    queryFn: () => conversationsApi.detail(conversationId!),
    enabled: !!conversationId,
    refetchInterval: (query) => {
      const hasGenerating = query.state.data?.quiz_sets.some(
        (qs) => qs.status === 'generating'
      )
      return hasGenerating ? 2000 : false
    },
  })
}

export function useCreateConversation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (title?: string) => conversationsApi.create(title),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '新建对话失败'))
    },
  })
}

export function useRenameConversation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) =>
      conversationsApi.rename(id, title),
    onSuccess: (_, { id }) => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.conversationDetail(id),
      })
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '重命名失败'))
    },
  })
}

export function useDeleteConversation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => conversationsApi.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      toast.success('对话已删除')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '删除对话失败'))
    },
  })
}

export function useUploadDocuments(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ files, docRole }: { files: File[]; docRole: DocumentRole }) => {
      if (!conversationId) throw new Error('请先选择或新建对话')
      return conversationsApi.uploadFiles(conversationId, files, docRole)
    },
    onSuccess: (_, { docRole }) => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      }
      toast.success(
        docRole === 'reference_bank'
          ? '参考题库已上传并完成风格提炼'
          : '资料已上传并完成两阶段模块规划'
      )
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '上传资料失败'))
    },
  })
}

export function useDeleteDocument(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (docId: string) => {
      if (!conversationId) throw new Error('对话无效')
      return conversationsApi.deleteDocument(conversationId, docId)
    },
    onSuccess: () => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      toast.success('资料已删除，知识模块已更新')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '删除资料失败'))
    },
  })
}

export function useSendChatMessage(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (message: string) => {
      if (!conversationId) throw new Error('请先选择或新建对话')
      return chatApi.send(conversationId, message)
    },
    onSuccess: () => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      }
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '发送消息失败'))
    },
  })
}

export function useQuizSet(quizSetId: string | null) {
  return useQuery({
    queryKey: QUERY_KEYS.quizSet(quizSetId ?? ''),
    queryFn: () => quizSetsApi.get(quizSetId!),
    enabled: !!quizSetId,
    refetchInterval: (query) => {
      const data = query.state.data
      if (!data) return false
      const isGenerating = data.quiz_set.status === 'generating'
      const hasPendingGrading = data.questions.some(
        (q) =>
          q.attempt.grading_status === 'queued' ||
          q.attempt.grading_status === 'grading'
      )
      return isGenerating || hasPendingGrading ? 2000 : false
    },
  })
}

export function useSubmitAnswer(quizSetId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({
      questionId,
      userAnswer,
    }: {
      questionId: string
      userAnswer: string | string[]
    }) => {
      if (!quizSetId) throw new Error('题集无效')
      return quizSetsApi.submitAnswer(quizSetId, questionId, userAnswer)
    },
    onSuccess: () => {
      if (quizSetId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.quizSet(quizSetId),
        })
      }
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '提交作答失败'))
    },
  })
}

export function useRetryGrade(quizSetId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (questionId: string) => {
      if (!quizSetId) throw new Error('题集无效')
      return quizSetsApi.retryGrade(quizSetId, questionId)
    },
    onSuccess: () => {
      if (quizSetId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.quizSet(quizSetId),
        })
      }
      toast.success('已重新加入批改队列')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '重新批改失败'))
    },
  })
}

export function useResumeQuizSet(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (quizSetId: string) => quizSetsApi.resume(quizSetId),
    onSuccess: (qs) => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.quizSet(qs.id) })
      toast.success('已触发断点续传，正在补跑未完成批次')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '继续生成失败'))
    },
  })
}
