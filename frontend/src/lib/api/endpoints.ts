import { apiClient } from '@/lib/api/client'
import type {
  ChatMessageResponse,
  Conversation,
  ConversationDetail,
  DocumentItem,
  DocumentRole,
  KnowledgeModule,
  QuizSetDetail,
  QuizSetSummary,
  ReferenceProfile,
  SettingsResponse,
  SubmitAnswerResponse,
} from '@/lib/types/api'

export const settingsApi = {
  get: async () => (await apiClient.get<SettingsResponse>('/settings')).data,
}

export const conversationsApi = {
  list: async () => (await apiClient.get<Conversation[]>('/conversations')).data,
  create: async (title?: string) =>
    (await apiClient.post<Conversation>('/conversations', { title })).data,
  rename: async (id: string, title: string) =>
    (await apiClient.patch<Conversation>(`/conversations/${id}`, { title })).data,
  delete: async (id: string) => {
    await apiClient.delete(`/conversations/${id}`)
  },
  detail: async (id: string) =>
    (await apiClient.get<ConversationDetail>(`/conversations/${id}/detail`)).data,
  uploadFiles: async (id: string, files: File[], docRole: DocumentRole) => {
    const form = new FormData()
    files.forEach((f) => form.append('files', f))
    form.append('doc_role', docRole)
    return (
      await apiClient.post<{
        documents: DocumentItem[]
        total_char_count: number
        modules: KnowledgeModule[]
        reference_profile: ReferenceProfile | null
      }>(`/conversations/${id}/documents`, form)
    ).data
  },
  deleteDocument: async (conversationId: string, docId: string) =>
    (
      await apiClient.delete<{
        documents: DocumentItem[]
        total_char_count: number
        modules: KnowledgeModule[]
        reference_profile: ReferenceProfile | null
      }>(`/conversations/${conversationId}/documents/${docId}`)
    ).data,
}

export const chatApi = {
  send: async (conversationId: string, message: string) =>
    (
      await apiClient.post<ChatMessageResponse>(
        `/conversations/${conversationId}/chat`,
        { message }
      )
    ).data,
}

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
}
