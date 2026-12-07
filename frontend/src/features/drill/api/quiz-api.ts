import { apiClient } from '@/lib/api/client'
import type {
  LocalExportResponse,
  QuizReviewSummary,
  QuizSetDetail,
  QuizSetSummary,
  SubmitAnswerResponse,
} from '@/types/api'

export const quizSetsApi = {
  get: async (quizSetId: string) =>
    (await apiClient.get<QuizSetDetail>(`/quiz-sets/${quizSetId}`)).data,
  submitAnswer: async (
    quizSetId: string,
    questionId: string,
    userAnswer: string | string[]
  ) =>
    (
      await apiClient.post<SubmitAnswerResponse>(
        `/quiz-sets/${quizSetId}/questions/${questionId}/submit`,
        { user_answer: userAnswer }
      )
    ).data,
  retryGrade: async (quizSetId: string, questionId: string) =>
    (
      await apiClient.post<SubmitAnswerResponse>(
        `/quiz-sets/${quizSetId}/questions/${questionId}/retry-grade`
      )
    ).data,
  resume: async (quizSetId: string) =>
    (await apiClient.post<QuizSetSummary>(`/quiz-sets/${quizSetId}/resume`)).data,
  explain: async (quizSetId: string, questionId: string) =>
    (
      await apiClient.post<SubmitAnswerResponse>(
        `/quiz-sets/${quizSetId}/questions/${questionId}/explain`
      )
    ).data,
  exportLocal: async (quizSetId: string, scope: 'all' | 'wrong') =>
    (
      await apiClient.post<LocalExportResponse>(
        `/quiz-sets/${quizSetId}/export-local`,
        null,
        { params: { scope } }
      )
    ).data,
  reviewLogs: async (quizSetId: string) =>
    (await apiClient.get<QuizReviewSummary>(`/quiz-sets/${quizSetId}/review-logs`)).data,
}
