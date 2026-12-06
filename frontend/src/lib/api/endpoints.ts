import { apiClient } from '@/lib/api/client'
import type {
  ChatMessageResponse,
  Conversation,
  ConversationDetail,
  DocumentContentItem,
  DocumentItem,
  DocumentRole,
  KnowledgeModule,
  LocalExportResponse,
  QuizReviewSummary,
  QuizSetDetail,
  QuizSetSummary,
  ReferenceProfile,
  ReviewResponse,
  SettingsResponse,
  SubmitAnswerResponse,
  UsageSummary,
  WeaknessProfile,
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
  documentContent: async (conversationId: string, docId: string) =>
    (
      await apiClient.get<DocumentContentItem>(
        `/conversations/${conversationId}/documents/${docId}/content`
      )
    ).data,
  uploadFiles: async (id: string, files: File[], docRole: DocumentRole) => {
    let latestData: {
      documents: DocumentItem[]
      total_char_count: number
      modules: KnowledgeModule[]
      reference_profile: ReferenceProfile | null
    } | null = null
    let uploadedCount = 0

    for (let idx = 0; idx < files.length; idx += 1) {
      const file = files[idx]
      const isLast = idx === files.length - 1
      const form = new FormData()
      form.append('files', file)
      form.append('doc_role', docRole)
      form.append('skip_planning', isLast ? 'false' : 'true')
      try {
        latestData = (
          await apiClient.post<{
            documents: DocumentItem[]
            total_char_count: number
            modules: KnowledgeModule[]
            reference_profile: ReferenceProfile | null
          }>(`/conversations/${id}/documents`, form)
        ).data
        uploadedCount += 1
      } catch (err) {
        if (uploadedCount > 0) {
          await conversationsApi.replan(id).catch(() => undefined)
        }
        throw err
      }
    }

    if (!latestData) {
      throw new Error('请选择至少一个文件')
    }
    return latestData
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
  batchDeleteDocuments: async (conversationId: string, docIds: string[]) =>
    (
      await apiClient.post<{
        documents: DocumentItem[]
        total_char_count: number
        modules: KnowledgeModule[]
        reference_profile: ReferenceProfile | null
      }>(`/conversations/${conversationId}/documents/batch-delete`, {
        doc_ids: docIds,
      })
    ).data,
  replan: async (conversationId: string) =>
    (
      await apiClient.post<{ planning_status: string }>(
        `/conversations/${conversationId}/replan`
      )
    ).data,
}

export const chatApi = {
  send: async (
    conversationId: string,
    message: string,
    images: string[] = []
  ) =>
    (
      await apiClient.post<ChatMessageResponse>(
        `/conversations/${conversationId}/chat`,
        { message, images }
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

export const reviewApi = {
  usage: async (conversationId: string) =>
    (
      await apiClient.get<UsageSummary>(
        `/conversations/${conversationId}/usage`
      )
    ).data,
  review: async (
    conversationId: string,
    filters?: { module_title?: string; question_type?: string }
  ) =>
    (
      await apiClient.get<ReviewResponse>(
        `/conversations/${conversationId}/review`,
        { params: filters }
      )
    ).data,
  weaknessProfile: async (conversationId: string) =>
    (
      await apiClient.get<WeaknessProfile>(
        `/conversations/${conversationId}/weakness-profile`
      )
    ).data,
}
