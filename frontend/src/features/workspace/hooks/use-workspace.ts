import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { getApiErrorMessage } from '@/lib/api/client'
import { QUERY_KEYS } from '@/lib/api/query-keys'
import type { DocumentRole } from '@/types/api'
import { conversationsApi } from '../api/workspace-api'

export function useConversations() {
  return useQuery({
    queryKey: QUERY_KEYS.conversations,
    queryFn: conversationsApi.list,
  })
}

export function useConversationDetail(conversationId: string | null) {
  return useQuery({
    queryKey: QUERY_KEYS.conversationDetail(conversationId ?? ''),
    queryFn: () => conversationsApi.detail(conversationId!),
    enabled: !!conversationId,
    refetchInterval: (query) => {
      const data = query.state.data
      const isPlanning = data?.conversation.planning_status === 'planning'
      const hasGenerating = data?.quiz_sets.some(
        (qs) => qs.status === 'generating'
      )
      return isPlanning || hasGenerating ? 2000 : false
    },
  })
}

export function useDocumentContent(
  conversationId: string | null,
  docId: string | null,
  enabled = true
) {
  return useQuery({
    queryKey: QUERY_KEYS.documentContent(conversationId ?? '', docId ?? ''),
    queryFn: () => conversationsApi.documentContent(conversationId!, docId!),
    enabled: Boolean(conversationId && docId && enabled),
  })
}

export function useCreateConversation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (title?: string) => conversationsApi.create(title),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '新建对话失败'))
    },
  })
}

export function useRenameConversation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) =>
      conversationsApi.rename(id, title),
    onSuccess: (_, { id }) => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.conversationDetail(id),
      })
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '重命名失败'))
    },
  })
}

export function useDeleteConversation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => conversationsApi.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      toast.success('对话已删除')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '删除对话失败'))
    },
  })
}

export function useUploadDocuments(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({
      files,
      docRole,
      targetConversationId,
    }: {
      files: File[]
      docRole: DocumentRole
      targetConversationId?: string
    }) => {
      const id = targetConversationId ?? conversationId
      if (!id) throw new Error('请先选择或新建对话')
      return conversationsApi.uploadFiles(id, files, docRole)
    },
    onSuccess: (_, { docRole, targetConversationId }) => {
      const id = targetConversationId ?? conversationId
      if (id) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(id),
        })
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.conversations })
      }
      toast.success(
        docRole === 'reference_bank'
          ? '参考题库已上传，正在后台提炼风格'
          : '资料已入库，Agent 1 正在后台规划模块'
      )
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '上传资料失败'))
    },
  })
}

export function useDeleteDocument(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (docId: string) => {
      if (!conversationId) throw new Error('对话无效')
      return conversationsApi.deleteDocument(conversationId, docId)
    },
    onSuccess: () => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      toast.success('资料已删除')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '删除资料失败'))
    },
  })
}

export function useBatchDeleteDocuments(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (docIds: string[]) => {
      if (!conversationId) throw new Error('对话无效')
      return conversationsApi.batchDeleteDocuments(conversationId, docIds)
    },
    onSuccess: (_, docIds) => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      toast.success(`已批量删除 ${docIds.length} 份资料`)
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '批量删除资料失败'))
    },
  })
}

export function useReplanModules(conversationId: string | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => {
      if (!conversationId) throw new Error('对话无效')
      return conversationsApi.replan(conversationId)
    },
    onSuccess: () => {
      if (conversationId) {
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.conversationDetail(conversationId),
        })
      }
      toast.success('已触发后台重新规划模块')
    },
    onError: (err: unknown) => {
      toast.error(getApiErrorMessage(err, '重新规划失败'))
    },
  })
}
