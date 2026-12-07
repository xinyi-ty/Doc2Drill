import { apiClient } from '@/lib/api/client'
import type { ReviewResponse, UsageSummary, WeaknessProfile } from '@/types/api'

export const reviewApi = {
  usage: async (conversationId: string) =>
    (await apiClient.get<UsageSummary>(`/conversations/${conversationId}/usage`)).data,
  review: async (
    conversationId: string,
    filters?: { module_title?: string; question_type?: string }
  ) =>
    (
      await apiClient.get<ReviewResponse>(`/conversations/${conversationId}/review`, {
        params: filters,
      })
    ).data,
  weaknessProfile: async (conversationId: string) =>
    (
      await apiClient.get<WeaknessProfile>(
        `/conversations/${conversationId}/weakness-profile`
      )
    ).data,
}
