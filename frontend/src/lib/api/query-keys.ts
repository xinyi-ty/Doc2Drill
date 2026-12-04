export const QUERY_KEYS = {
  settings: ['settings'] as const,
  conversations: ['conversations'] as const,
  conversationDetail: (id: string) => ['conversations', id, 'detail'] as const,
  documentContent: (convId: string, docId: string) =>
    ['conversations', convId, 'documents', docId, 'content'] as const,
  conversationUsage: (id: string) => ['conversations', id, 'usage'] as const,
  conversationReview: (id: string) => ['conversations', id, 'review'] as const,
  conversationWeakness: (id: string) => ['conversations', id, 'weakness'] as const,
  quizSet: (id: string) => ['quiz-sets', id] as const,
  quizReviewLogs: (id: string) => ['quiz-sets', id, 'review-logs'] as const,
}
