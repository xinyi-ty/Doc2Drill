'use client'

import {
  Moon,
  PanelLeftClose,
  Pencil,
  Search,
  Settings,
  SquarePen,
  Sun,
  Trash2,
  X,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { QuizFlowLogo } from '@/components/common/QuizFlowLogo'
import { useSettings } from '@/features/settings'
import {
  useConversations,
  useDeleteConversation,
  useRenameConversation,
} from '../hooks/use-workspace'
import { useWorkspaceStore } from '../stores/workspace-store'

interface ConversationSidebarProps {
  onOpenSettings: () => void
}

export function ConversationSidebar({ onOpenSettings }: ConversationSidebarProps) {
  const { data: conversations = [], isLoading } = useConversations()
  const { data: settings } = useSettings()
  const renameConv = useRenameConversation()
  const deleteConv = useDeleteConversation()

  const {
    activeConversationId,
    isDraftNewConversation,
    isSidebarCollapsed,
    theme,
    startNewConversation,
    setActiveConversationId,
    toggleSidebarCollapsed,
    toggleTheme,
  } = useWorkspaceStore()

  const [renamingTarget, setRenamingTarget] = useState<{
    id: string
    title: string
  } | null>(null)
  const [isSearchOpen, setIsSearchOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')

  const filteredConversations = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return conversations
    return conversations.filter((conv) => conv.title.toLowerCase().includes(q))
  }, [conversations, searchQuery])

  const handleSaveRename = () => {
    if (!renamingTarget) return
    const trimmed = renamingTarget.title.trim()
    if (!trimmed) {
      setRenamingTarget(null)
      return
    }
    renameConv.mutate(
      { id: renamingTarget.id, title: trimmed },
      { onSuccess: () => setRenamingTarget(null) }
    )
  }

  const handleDelete = (id: string) => {
    deleteConv.mutate(id, {
      onSuccess: () => {
        if (activeConversationId === id) {
          const remaining = conversations.filter((c) => c.id !== id)
          if (remaining[0]) {
            setActiveConversationId(remaining[0].id)
          } else {
            startNewConversation()
          }
        }
      },
    })
  }

  const toggleSearch = () => {
    setIsSearchOpen((prev) => {
      if (prev) setSearchQuery('')
      return !prev
    })
  }

  return (
    <>
      <aside
        aria-label="对话历史侧栏"
        className={`h-full shrink-0 overflow-hidden bg-[var(--bg-sidebar)] text-[var(--text-primary)] transition-[width,opacity] duration-200 ease-out ${
          isSidebarCollapsed
            ? 'pointer-events-none w-0 border-r-0 opacity-0'
            : 'w-60 border-r border-[var(--border-subtle)] opacity-100'
        }`}
      >
        <div className="flex h-full w-60 flex-col">
          {/* 顶部：左放透明图标 + QuizFlow，右侧并排搜索图标 + 收起图标 */}
          <div className="flex items-center justify-between px-3 pt-3 pb-1.5">
            <div className="flex items-center gap-2 px-1">
              <QuizFlowLogo className="h-[22px] w-[22px] shrink-0" />
              <span className="text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
                QuizFlow
              </span>
            </div>
            <div className="flex items-center gap-0.5">
              <button
                type="button"
                onClick={toggleSearch}
                title="搜索历史对话"
                aria-label="搜索历史对话"
                className={`rounded-lg p-1.5 transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] ${
                  isSearchOpen
                    ? 'bg-[var(--bg-hover)] text-[var(--text-primary)]'
                    : 'text-[var(--text-secondary)]'
                }`}
              >
                <Search className="h-4 w-4" />
              </button>
              <button
                type="button"
                onClick={toggleSidebarCollapsed}
                title="收起侧栏 ([)"
                aria-label="收起侧栏"
                className="rounded-lg p-1.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                <PanelLeftClose className="h-4 w-4" />
              </button>
            </div>
          </div>

          {/* 轻量按需搜索栏 */}
          {isSearchOpen && (
            <div className="px-2.5 pb-1.5">
              <div className="relative flex items-center">
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      setSearchQuery('')
                      setIsSearchOpen(false)
                    }
                  }}
                  autoFocus
                  placeholder="筛选历史对话..."
                  aria-label="历史对话关键词"
                  className="w-full rounded-lg bg-[var(--bg-elevated)] py-1.5 pr-7 pl-2.5 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => {
                    if (searchQuery) setSearchQuery('')
                    else setIsSearchOpen(false)
                  }}
                  aria-label="关闭搜索"
                  className="absolute right-1.5 rounded p-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            </div>
          )}

          {/* 新对话：点击仅进入空白新建页，不立即请求创建 */}
          <div className="px-2 pb-2">
            <button
              type="button"
              onClick={startNewConversation}
              className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] transition-colors ${
                isDraftNewConversation && !activeConversationId
                  ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                  : 'text-[var(--text-primary)] hover:bg-[var(--bg-hover)]'
              }`}
            >
              <SquarePen className="h-4 w-4 shrink-0 text-[var(--text-secondary)]" />
              <span>新对话</span>
            </button>
          </div>

          {/* Codex 风格极简历史列表 */}
          <div className="flex-1 space-y-0.5 overflow-y-auto px-2 py-0.5">
            {isLoading ? (
              <p className="px-2.5 py-3 text-xs text-[var(--text-muted)]">
                加载对话历史中...
              </p>
            ) : filteredConversations.length === 0 ? (
              <p className="px-2.5 py-3 text-xs text-[var(--text-muted)]">
                {searchQuery.trim() ? '没有匹配的对话' : '暂无历史对话'}
              </p>
            ) : (
              filteredConversations.map((conv) => {
                const isActive = conv.id === activeConversationId
                return (
                  <div
                    key={conv.id}
                    role="button"
                    tabIndex={0}
                    onClick={() => setActiveConversationId(conv.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        setActiveConversationId(conv.id)
                      }
                    }}
                    className={`group relative flex cursor-pointer items-center rounded-lg px-2.5 py-1.5 text-[13px] transition-colors ${
                      isActive
                        ? 'bg-[var(--bg-active)] text-[var(--text-primary)]'
                        : 'text-[var(--text-primary)]/85 hover:bg-[var(--bg-hover)]'
                    }`}
                  >
                    <span className="block w-full truncate pr-14">
                      {conv.title}
                    </span>
                    <div
                      className={`pointer-events-none absolute inset-y-0 right-1 flex items-center gap-0.5 rounded-r-lg pl-5 pr-1 opacity-0 transition-opacity group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100 bg-gradient-to-l ${
                        isActive
                          ? 'from-[var(--bg-active)] via-[var(--bg-active)] to-transparent'
                          : 'from-[var(--bg-hover)] via-[var(--bg-hover)] to-transparent'
                      }`}
                    >
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation()
                          setRenamingTarget({ id: conv.id, title: conv.title })
                        }}
                        onKeyDown={(e) => e.stopPropagation()}
                        title="重命名"
                        aria-label="重命名对话"
                        className="rounded p-1 text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)]"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation()
                          handleDelete(conv.id)
                        }}
                        onKeyDown={(e) => e.stopPropagation()}
                        title="删除对话"
                        aria-label="删除对话"
                        className="rounded p-1 text-[var(--text-muted)] transition-colors hover:text-[var(--status-error)]"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                )
              })
            )}
          </div>

          {/* 底部：主题切换 + API 设置 */}
          <div className="flex items-center gap-1 px-2 py-2.5">
            <button
              type="button"
              onClick={toggleTheme}
              title={theme === 'light' ? '切换到深色模式' : '切换到浅色模式'}
              className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            >
              {theme === 'light' ? (
                <>
                  <Moon className="h-3.5 w-3.5" />
                  <span>深色</span>
                </>
              ) : (
                <>
                  <Sun className="h-3.5 w-3.5" />
                  <span>浅色</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={onOpenSettings}
              className="flex flex-1 items-center justify-between rounded-lg px-2.5 py-1.5 text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            >
              <span className="flex items-center gap-1.5">
                <Settings className="h-3.5 w-3.5" />
                <span>API 设置</span>
              </span>
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  settings?.has_api_key
                    ? 'bg-[var(--status-correct)]'
                    : 'bg-[var(--status-warn)]'
                }`}
                title={settings?.has_api_key ? '已配置 API Key' : '未配置 API Key'}
              />
            </button>
          </div>
        </div>
      </aside>

      {/* Codex 风格居中重命名对话框（图 4） */}
      {renamingTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
          onClick={() => setRenamingTarget(null)}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="rename-dialog-title"
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md rounded-3xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-xl"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3
                  id="rename-dialog-title"
                  className="text-base font-semibold text-[var(--text-primary)]"
                >
                  重命名对话
                </h3>
                <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                  保持简短且易于识别
                </p>
              </div>
              <button
                type="button"
                onClick={() => setRenamingTarget(null)}
                aria-label="关闭"
                className="rounded-full p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <input
              type="text"
              value={renamingTarget.title}
              onChange={(e) =>
                setRenamingTarget((prev) =>
                  prev ? { ...prev, title: e.target.value } : null
                )
              }
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleSaveRename()
                if (e.key === 'Escape') setRenamingTarget(null)
              }}
              autoFocus
              className="mt-4 w-full rounded-xl border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-3.5 py-2.5 text-sm text-[var(--text-primary)] focus:outline-none"
            />

            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setRenamingTarget(null)}
                className="rounded-full border border-[var(--border-subtle)] px-4 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                取消
              </button>
              <button
                type="button"
                onClick={handleSaveRename}
                disabled={renameConv.isPending || !renamingTarget.title.trim()}
                className="rounded-full bg-[var(--accent-primary)] px-4 py-1.5 text-xs font-medium text-[var(--accent-primary-fg)] transition-colors hover:bg-[var(--accent-primary-hover)] disabled:opacity-40"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
