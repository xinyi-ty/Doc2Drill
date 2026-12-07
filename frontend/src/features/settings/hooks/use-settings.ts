import { useQuery } from '@tanstack/react-query'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import { settingsApi } from '../api/settings-api'

export function useSettings() {
  return useQuery({
    queryKey: QUERY_KEYS.settings,
    queryFn: settingsApi.get,
  })
}
