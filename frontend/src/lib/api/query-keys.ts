export const QUERY_KEYS = {
  settings: ['settings'] as const,
  conversations: ['conversations'] as const,
  conversationDetail: (id: string) => ['conversations', id, 'detail'] as const,
  quizSet: (id: string) => ['quiz-sets', id] as const,
}
