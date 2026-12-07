import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { getApiErrorMessage } from '@/lib/api/client'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import { quizSetsApi } from '../api/quiz-api'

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
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.quizSet(quizSetId) })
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
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.quizSet(quizSetId) })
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
