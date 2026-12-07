import { useQuery } from '@tanstack/react-query'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import { quizSetsApi } from '@/features/drill'
import { reviewApi } from '../api/review-api'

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
