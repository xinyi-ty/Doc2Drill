import { apiClient } from '@/lib/api/client'
import type { SettingsResponse } from '@/types/api'

export const settingsApi = {
  get: async () => (await apiClient.get<SettingsResponse>('/settings')).data,
}
