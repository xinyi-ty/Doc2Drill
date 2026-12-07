import { apiClient } from '@/lib/api/client'
import type {
  Conversation,
  ConversationDetail,
  DocumentContentItem,
  DocumentItem,
  DocumentRole,
  KnowledgeModule,
  ReferenceProfile,
} from '@/types/api'

interface WorkspaceSnapshotPayload {
  documents: DocumentItem[]
  total_char_count: number
  modules: KnowledgeModule[]
  reference_profile: ReferenceProfile | null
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
    let latestData: WorkspaceSnapshotPayload | null = null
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
          await apiClient.post<WorkspaceSnapshotPayload>(
            `/conversations/${id}/documents`,
            form
          )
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
      await apiClient.delete<WorkspaceSnapshotPayload>(
        `/conversations/${conversationId}/documents/${docId}`
      )
    ).data,
  batchDeleteDocuments: async (conversationId: string, docIds: string[]) =>
    (
      await apiClient.post<WorkspaceSnapshotPayload>(
        `/conversations/${conversationId}/documents/batch-delete`,
        { doc_ids: docIds }
      )
    ).data,
  replan: async (conversationId: string) =>
    (
      await apiClient.post<{ planning_status: string }>(
        `/conversations/${conversationId}/replan`
      )
    ).data,
}
