'use client'

import { Check, MessageSquare, Pencil, Plus, Settings, Trash2, X } from 'lucide-react'
import { useState } from 'react'
import {
  useConversations,
  useCreateConversation,
  useDeleteConversation,
  useRenameConversation,
  useSettings,
} from '@/lib/hooks/use-workspace'
import { useWorkspaceStore } from '@/lib/stores/workspace-store'

interface ConversationSidebarProps {
  onOpenSettings: () => void
}

export function ConversationSidebar({ onOpenSettings }: ConversationSidebarProps) {
  const { data: conversations = [], isLoading } = useConversations()
  const { data: settings } = useSettings()
  const createConv = useCreateConversation()
  const renameConv = useRenameConversation()
  const deleteConv = useDeleteConversation()

  const { activeConversationId, setActiveConversationId } = useWorkspaceStore()
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingTitle, setEditingTitle] = useState('')

  const handleCreate = () => {
    createConv.mutate(undefined, {
      onSuccess: (conv) => setActiveConversationId(conv.id),
    })
  }

  const handleSaveRename = (id: string) => {
    const trimmed = editingTitle.trim()
    if (!trimmed) {
      setEditingId(null)
      return
    }
    renameConv.mutate(
      { id, title: trimmed },
      { onSuccess: () => setEditingId(null) }
    )
  }

  const handleDelete = (id: string) => {
    deleteConv.mutate(id, {
      onSuccess: () => {
        if (activeConversationId === id) {
          const remaining = conversations.filter((c) => c.id !== id)
          setActiveConversationId(remaining[0]?.id ?? null)
        }
      },
    })
  }

  return (
    <aside className="flex h-full w-64 shrink-0 flex-col border-r border-slate-200 bg-slate-900 text-slate-100">
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
        <div>
          <h1 className="text-base font-semibold tracking-tight text-white">DOC2Drill</h1>
          <p className="text-xs text-slate-400">对话式多 Agent 刷题</p>
        </div>
        <button
          type="button"
          onClick={handleCreate}
          disabled={createConv.isPending}
          title="新建对话"
          className="inline-flex items-center gap-1 rounded-lg bg-teal-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-teal-500 disabled:opacity-50"
        >
          <Plus className="h-3.5 w-3.5" />
          新对话
        </button>
      </div>

      <div className="flex-1 space-y-1 overflow-y-auto p-2">
        {isLoading ? (
          <p className="px-3 py-4 text-xs text-slate-400">加载对话历史中...</p>
        ) : conversations.length === 0 ? (
          <p className="px-3 py-4 text-xs text-slate-400">
            暂无历史对话，点击右上角“新对话”开始
          </p>
        ) : (
          conversations.map((conv) => {
            const isActive = conv.id === activeConversationId
            const isEditing = editingId === conv.id
            return (
              <div
                key={conv.id}
                className={`group flex items-center justify-between rounded-lg px-2.5 py-2 text-sm transition ${
                  isActive
                    ? 'bg-slate-800 text-white'
                    : 'text-slate-300 hover:bg-slate-800/60 hover:text-white'
                }`}
              >
                {isEditing ? (
                  <div className="flex w-full items-center gap-1">
                    <input
                      type="text"
                      value={editingTitle}
                      onChange={(e) => setEditingTitle(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') handleSaveRename(conv.id)
                        if (e.key === 'Escape') setEditingId(null)
                      }}
                      autoFocus
                      className="w-full rounded bg-slate-700 px-2 py-0.5 text-xs text-white focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => handleSaveRename(conv.id)}
                      className="p-1 text-emerald-400 hover:text-emerald-300"
                    >
                      <Check className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      className="p-1 text-slate-400 hover:text-slate-200"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => setActiveConversationId(conv.id)}
                      className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    >
                      <MessageSquare className="h-4 w-4 shrink-0 text-slate-400" />
                      <span className="truncate">{conv.title}</span>
                    </button>
                    <div className="ml-1 hidden shrink-0 items-center gap-0.5 group-hover:flex">
                      <button
                        type="button"
                        onClick={() => {
                          setEditingId(conv.id)
                          setEditingTitle(conv.title)
                        }}
                        title="重命名"
                        className="rounded p-1 text-slate-400 hover:bg-slate-700 hover:text-white"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDelete(conv.id)}
                        title="删除对话"
                        className="rounded p-1 text-slate-400 hover:bg-slate-700 hover:text-rose-400"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </>
                )}
              </div>
            )
          })
        )}
      </div>

      <div className="border-t border-slate-800 p-3">
        <button
          type="button"
          onClick={onOpenSettings}
          className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-xs text-slate-300 hover:bg-slate-800 hover:text-white"
        >
          <span className="flex items-center gap-2">
            <Settings className="h-4 w-4" />
            API 设置
          </span>
          <span
            className={`h-2 w-2 rounded-full ${
              settings?.has_api_key ? 'bg-emerald-400' : 'bg-amber-400'
            }`}
            title={settings?.has_api_key ? '已配置' : '未配置'}
          />
        </button>
      </div>
    </aside>
  )
}
