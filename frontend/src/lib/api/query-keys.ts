export const QUERY_KEYS = {
  settings: ['settings'] as const,
  conversations: ['conversations'] as const,
  conversationDetail: (id: string) => ['conversations', id, 'detail'] as const,
  conversationUsage: (id: string) => ['conversations', id, 'usage'] as const,
  conversationReview: (id: string) => ['conversations', id, 'review'] as const,
  quizSet: (id: string) => ['quiz-sets', id] as const,
}
