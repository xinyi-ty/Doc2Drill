import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { getApiErrorMessage } from '@/lib/api/client'
import {
  chatApi,
  conversationsApi,
  quizSetsApi,
  reviewApi,
  settingsApi,
} from '@/lib/api/endpoints'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import type { ConversationDetail, DocumentRole } from '@/lib/types/api'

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
      const data = query.state.data
      const isPlanning = data?.conversation.planning_status === 'planning'
      const hasGenerating = data?.quiz_sets.some(
        (qs) => qs.status === 'generating'
      )
      return isPlanning || hasGenerating ? 2000 : false
    },
  })
}

export function useDocumentContent(
  conversationId: string | null,
  docId: string | null,
  enabled = true
) {
  return useQuery({
    queryKey: QUERY_KEYS.documentContent(conversationId ?? '', docId ?? ''),
    queryFn: () => conversationsApi.documentContent(conversationId!, docId!),
    enabled: Boolean(conversationId && docId && enabled),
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
    mutationFn: ({
      files,
      docRole,
      targetConversationId,
    }: {
      files: File[]
      docRole: DocumentRole
      targetConversationId?: string
    }) => {
      const id = targetConversationId ?? conversationId
      if (!id) throw new Error('请先选择或新建对话')
      return conversationsApi.uploadFiles(id, files, docRole)
    },
    onSuccess: (_, { docRole, targetConversationId }) => {
      const id = targetConversationId ?? conversationId
      if (id) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(id),
        })
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      }
      toast.success(
        docRole === 'reference_bank'
          ? '参考题库已上传，正在后台提炼风格'
          : '资料已入库，Agent 1 正在后台规划模块'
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
      toast.success('资料已删除')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '删除资料失败'))
    },
  })
}

export function useBatchDeleteDocuments(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (docIds: string[]) => {
      if (!conversationId) throw new Error('对话无效')
      return conversationsApi.batchDeleteDocuments(conversationId, docIds)
    },
    onSuccess: (_, docIds) => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      toast.success(`已批量删除 ${docIds.length} 份资料`)
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '批量删除资料失败'))
    },
  })
}

export function useReplanModules(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => {
      if (!conversationId) throw new Error('对话无效')
      return conversationsApi.replan(conversationId)
    },
    onSuccess: () => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      toast.success('已触发后台重新规划模块')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '重新规划失败'))
    },
  })
}

export function useSendChatMessage(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({
      message,
      images,
      targetConversationId,
    }: {
      message: string
      images?: string[]
      targetConversationId?: string
    }) => {
      const id = targetConversationId ?? conversationId
      if (!id) throw new Error('请先选择或新建对话')
      return chatApi.send(id, message, images ?? [])
    },
    onSuccess: (data, { targetConversationId }) => {
      const id = targetConversationId ?? conversationId
      if (data.context_usage?.compacted_this_turn) {
        toast.info('对话达到上下文阈值，已自动压缩早期历史')
      }
      if (id) {
        const detailKey = QUERY_KEYS.conversationDetail(id)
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
        queryClient.invalidateQueries({ queryKey: detailKey })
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

export function useExplainQuestion(quizSetId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (questionId: string) => {
      if (!quizSetId) throw new Error('题集无效')
      return quizSetsApi.explain(quizSetId, questionId)
    },
    onSuccess: () => {
      if (quizSetId) {
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.quizSet(quizSetId) })
      }
      toast.success('已加入后台解析队列')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '生成解析失败'))
    },
  })
}

export function useExportLocal(quizSetId: string | null) {
  return useMutation({
    mutationFn: (scope: 'all' | 'wrong') => {
      if (!quizSetId) throw new Error('题集无效')
      return quizSetsApi.exportLocal(quizSetId, scope)
    },
    onSuccess: (res) => {
      toast.success(`已导出 ${res.question_count} 题至 ${res.file_path}`)
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '本地导出失败'))
    },
  })
}

export function useConversationUsage(conversationId: string | null) {
  return useQuery({
    queryKey: QUERY_KEYS.conversationUsage(conversationId ?? ''),
    queryFn: () => reviewApi.usage(conversationId!),
    enabled: !!conversationId,
  })
}

export function useConversationReview(
  conversationId: string | null,
  filters?: { module_title?: string; question_type?: string }
) {
  return useQuery({
    queryKey: [...QUERY_KEYS.conversationReview(conversationId ?? ''), filters],
    queryFn: () => reviewApi.review(conversationId!, filters),
    enabled: !!conversationId,
  })
}

export function useWeaknessProfile(conversationId: string | null) {
  return useQuery({
    queryKey: QUERY_KEYS.conversationWeakness(conversationId ?? ''),
    queryFn: () => reviewApi.weaknessProfile(conversationId!),
    enabled: !!conversationId,
  })
}

export function useQuizReviewLogs(quizSetId: string | null, enabled = false) {
  return useQuery({
    queryKey: QUERY_KEYS.quizReviewLogs(quizSetId ?? ''),
    queryFn: () => quizSetsApi.reviewLogs(quizSetId!),
    enabled: !!quizSetId && enabled,
  })
}
