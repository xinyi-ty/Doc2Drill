'use client'

import {
  BookMarked,
  Check,
  Copy,
  FileText,
  Layers,
  Loader2,
  Maximize2,
  Minimize2,
  RefreshCw,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '@/components/common/MarkdownContent'
import { DrillPanel } from '@/components/drill/DrillPanel'
import {
  useBatchDeleteDocuments,
  useConversationDetail,
  useDeleteDocument,
  useDocumentContent,
  useReplanModules,
  useSettings,
} from '@/lib/hooks/use-workspace'
import {
  type RightTab,
  useWorkspaceStore,
} from '@/lib/stores/workspace-store'

function getTabIcon(tab: RightTab) {
  if (tab.type === 'materials') return <Layers className="h-3.5 w-3.5 shrink-0" />
  if (tab.type === 'document') return <FileText className="h-3.5 w-3.5 shrink-0" />
  return <Sparkles className="h-3.5 w-3.5 shrink-0" />
}

function MaterialsTabContent({ conversationId }: { conversationId: string | null }) {
  const { data: detail, isLoading } = useConversationDetail(conversationId)
  const { data: settings } = useSettings()
  const deleteDoc = useDeleteDocument(conversationId)
  const batchDeleteDocs = useBatchDeleteDocuments(conversationId)
  const replanModules = useReplanModules(conversationId)
  const { openDocumentTab, closeRightTab } = useWorkspaceStore()

  const [isBatchMode, setIsBatchMode] = useState(false)
  const [selectedDocIds, setSelectedDocIds] = useState<string[]>([])

  if (!conversationId) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-xs text-[var(--text-muted)]">
        开始对话并上传资料后，可在此查看文件与知识模块
      </div>
    )
  }

  if (isLoading || !detail) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-xs text-[var(--text-secondary)]">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        加载资料与模块中...
      </div>
    )
  }

  const maxChars = settings?.max_conversation_chars ?? 250000
  const usagePct = Math.min(100, Math.round((detail.total_char_count / maxChars) * 100))

  return (
    <div className="flex-1 space-y-6 overflow-y-auto px-5 py-5">
      {/* 配额统计 */}
      <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
        <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>资料容量（{detail.documents.length} 份文件 · {detail.modules.length} 个模块）</span>
          <span className="tabular-nums font-medium text-[var(--text-primary)]">
            {detail.total_char_count.toLocaleString()} / {maxChars.toLocaleString()} 字
          </span>
        </div>
        <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
          <div
            style={{ width: `${usagePct}%` }}
            className="h-full rounded-full bg-[var(--accent-primary)] transition-[width]"
          />
        </div>
      </div>

      {/* 规划状态报错重试 */}
      {detail.conversation.planning_status === 'failed' && (
        <div className="flex items-center justify-between gap-2 rounded-2xl border border-[var(--status-error)]/30 bg-[var(--status-error-soft)] px-4 py-3 text-xs text-[var(--status-error)]">
          <span className="truncate">
            模块规划失败：{detail.conversation.planning_error || '未知错误'}
          </span>
          <button
            type="button"
            onClick={() => replanModules.mutate()}
            disabled={replanModules.isPending}
            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--status-error)] px-3 py-1 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
          >
            <RefreshCw className="h-3 w-3" />
            重新规划
          </button>
        </div>
      )}

      {/* 文件列表：点击预览或批量勾选删除 */}
      <div>
        <div className="mb-2.5 flex items-center justify-between gap-2">
          <h3 className="text-xs font-semibold text-[var(--text-secondary)]">
            {isBatchMode
              ? `已选择 ${selectedDocIds.length} / ${detail.documents.length} 份`
              : '已上传文件（点击预览）'}
          </h3>
          {detail.documents.length > 0 && (
            <div className="flex items-center gap-1.5">
              {isBatchMode ? (
                <>
                  <button
                    type="button"
                    onClick={() =>
                      setSelectedDocIds((prev) =>
                        prev.length === detail.documents.length
                          ? []
                          : detail.documents.map((d) => d.id)
                      )
                    }
                    className="rounded-full px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                  >
                    {selectedDocIds.length === detail.documents.length
                      ? '全不选'
                      : '全选'}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setIsBatchMode(false)
                      setSelectedDocIds([])
                    }}
                    className="rounded-full px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={selectedDocIds.length === 0 || batchDeleteDocs.isPending}
                    onClick={() => {
                      const idsToDelete = [...selectedDocIds]
                      batchDeleteDocs.mutate(idsToDelete, {
                        onSuccess: () => {
                          idsToDelete.forEach((id) => closeRightTab(`doc:${id}`))
                          setIsBatchMode(false)
                          setSelectedDocIds([])
                        },
                      })
                    }}
                    className="inline-flex items-center gap-1 rounded-full bg-[var(--status-error)] px-3 py-1 text-[11px] font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-40"
                  >
                    {batchDeleteDocs.isPending
                      ? '删除中...'
                      : `删除所选 (${selectedDocIds.length})`}
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setIsBatchMode(true)
                    setSelectedDocIds([])
                  }}
                  className="rounded-full px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                >
                  批量管理
                </button>
              )}
            </div>
          )}
        </div>
        {detail.documents.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-[var(--border-strong)] px-4 py-6 text-center text-xs text-[var(--text-muted)]">
            暂无文件，可在对话输入框左下角点击图标上传
          </div>
        ) : (
          <div className="space-y-1.5">
            {detail.documents.map((doc) => {
              const isRef = doc.doc_role === 'reference_bank'
              const isChecked = selectedDocIds.includes(doc.id)
              const handleRowClick = () => {
                if (isBatchMode) {
                  setSelectedDocIds((prev) =>
                    prev.includes(doc.id)
                      ? prev.filter((id) => id !== doc.id)
                      : [...prev, doc.id]
                  )
                } else {
                  openDocumentTab(doc.id, doc.filename)
                }
              }

              return (
                <div
                  key={doc.id}
                  onClick={handleRowClick}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      handleRowClick()
                    }
                  }}
                  className={`group flex cursor-pointer items-center justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-xs transition-colors ${
                    isBatchMode && isChecked
                      ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)]'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-hover)]'
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    {isBatchMode && (
                      <span
                        className={`inline-flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                          isChecked
                            ? 'border-[var(--accent-primary)] bg-[var(--accent-primary)] text-[var(--accent-primary-fg)]'
                            : 'border-[var(--border-strong)] bg-[var(--bg-canvas)]'
                        }`}
                      >
                        {isChecked && <Check className="h-3 w-3" />}
                      </span>
                    )}
                    {isRef ? (
                      <BookMarked className="h-4 w-4 shrink-0 text-[var(--accent-ref)]" />
                    ) : (
                      <FileText className="h-4 w-4 shrink-0 text-[var(--text-secondary)]" />
                    )}
                    <span className="truncate font-medium text-[var(--text-primary)]">
                      {doc.filename}
                    </span>
                    {isRef && (
                      <span className="shrink-0 rounded-full bg-[var(--accent-ref-soft)] px-2 py-0.5 text-[10px] font-medium text-[var(--accent-ref)]">
                        参考题库
                      </span>
                    )}
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <span className="tabular-nums text-[11px] text-[var(--text-muted)]">
                      {doc.char_count.toLocaleString()} 字
                    </span>
                    {!isBatchMode && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation()
                          deleteDoc.mutate(doc.id, {
                            onSuccess: () => closeRightTab(`doc:${doc.id}`),
                          })
                        }}
                        disabled={deleteDoc.isPending}
                        title="删除文件"
                        aria-label={`删除 ${doc.filename}`}
                        className="rounded-md p-1 text-[var(--text-muted)] opacity-0 transition-opacity group-hover:opacity-100 hover:text-[var(--status-error)] disabled:opacity-40"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* 参考题库风格 */}
      {detail.reference_profile && (
        <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3 text-xs leading-relaxed text-[var(--text-primary)]">
          <div className="mb-1 font-semibold text-[var(--accent-ref)]">
            参考题库风格摘要
          </div>
          <p className="text-[var(--text-secondary)]">
            {detail.reference_profile.style_summary}
          </p>
        </div>
      )}

      {/* 知识模块 */}
      <div>
        <h3 className="mb-2.5 text-xs font-semibold text-[var(--text-secondary)]">
          知识模块（{detail.modules.length}）
        </h3>
        {detail.modules.length === 0 ? (
          <p className="text-xs text-[var(--text-muted)]">
            {detail.conversation.planning_status === 'planning'
              ? 'Agent 1 正在拆分知识模块...'
              : '上传学习资料后将自动规划知识模块'}
          </p>
        ) : (
          <div className="space-y-2">
            {detail.modules.map((mod, idx) => (
              <div
                key={mod.id}
                className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3"
              >
                <div className="flex items-center gap-2 text-xs font-semibold text-[var(--text-primary)]">
                  <span className="tabular-nums rounded-md bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]">
                    M{idx + 1}
                  </span>
                  <span className="truncate">{mod.title}</span>
                </div>
                <p className="mt-1.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                  {mod.summary}
                </p>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

function DocumentPreviewTabContent({
  conversationId,
  docId,
  filename,
}: {
  conversationId: string | null
  docId: string
  filename: string
}) {
  const isMarkdown = filename.toLowerCase().endsWith('.md')
  const { data, isLoading, isError } = useDocumentContent(
    conversationId,
    docId,
    isMarkdown
  )
  const [copied, setCopied] = useState(false)

  if (!isMarkdown) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center">
        <FileText className="h-8 w-8 text-[var(--text-muted)]" />
        <p className="text-sm font-medium text-[var(--text-primary)]">
          不支持阅览该文件
        </p>
        <p className="text-xs text-[var(--text-muted)]">{filename}</p>
      </div>
    )
  }

  if (isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center p-8 text-xs text-[var(--text-secondary)]">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        正在加载 Markdown 内容...
      </div>
    )
  }

  if (isError || !data) {
    return (
      <div className="flex flex-1 items-center justify-center p-8 text-xs text-[var(--status-error)]">
        加载文件内容失败
      </div>
    )
  }

  const handleCopyDoc = async () => {
    try {
      await navigator.clipboard.writeText(data.content_text)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // Ignore clipboard failure in restricted contexts.
    }
  }

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-5 py-2 text-xs text-[var(--text-muted)]">
        <span className="truncate font-medium text-[var(--text-secondary)]">
          {data.filename}
        </span>
        <div className="flex shrink-0 items-center gap-2">
          <span className="tabular-nums">
            {data.char_count.toLocaleString()} 字
          </span>
          <button
            type="button"
            onClick={handleCopyDoc}
            title="复制 Markdown 原文"
            aria-label="复制 Markdown 原文"
            className="inline-flex items-center gap-1 rounded-md p-1 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            {copied ? (
              <Check className="h-3.5 w-3.5" />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
          </button>
        </div>
      </div>
      <div className="flex-1 overflow-y-auto px-6 py-5">
        <div className="mx-auto max-w-[68ch]">
          <MarkdownContent content={data.content_text} />
        </div>
      </div>
    </div>
  )
}

export function RightWorkspacePanel() {
  const {
    activeConversationId,
    rightTabs,
    activeRightTabId,
    isRightFullscreen,
    rightPanelWidth,
    setActiveRightTab,
    closeRightTab,
    closeRightPanel,
    toggleRightFullscreen,
  } = useWorkspaceStore()

  if (rightTabs.length === 0 || !activeRightTabId) return null

  const activeTab =
    rightTabs.find((t) => t.id === activeRightTabId) ?? rightTabs[rightTabs.length - 1]

  return (
    <aside
      aria-label="右侧工作区面板"
      style={isRightFullscreen ? undefined : { width: `${rightPanelWidth}%` }}
      className={`flex h-full flex-col bg-[var(--bg-canvas)] ${
        isRightFullscreen ? 'min-w-0 flex-1' : 'min-w-[340px] shrink-0'
      }`}
    >
      {/* Codex 风格顶部可滑动标签栏（图 7） */}
      <header className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5">
        <div className="no-scrollbar flex min-w-0 flex-1 items-center gap-1 overflow-x-auto py-1">
          {rightTabs.map((tab) => {
            const isActive = tab.id === activeTab.id
            return (
              <div
                key={tab.id}
                onClick={() => setActiveRightTab(tab.id)}
                role="tab"
                aria-selected={isActive}
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    setActiveRightTab(tab.id)
                  }
                }}
                className={`group flex max-w-[180px] shrink-0 cursor-pointer items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs transition-colors ${
                  isActive
                    ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                    : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                }`}
              >
                {getTabIcon(tab)}
                <span className="truncate">{tab.title}</span>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    closeRightTab(tab.id)
                  }}
                  aria-label={`关闭 ${tab.title}`}
                  className={`rounded p-0.5 transition-opacity hover:bg-[var(--bg-surface)] ${
                    isActive
                      ? 'opacity-70 hover:opacity-100'
                      : 'opacity-0 group-hover:opacity-70 hover:!opacity-100'
                  }`}
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            )
          })}
        </div>

        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            onClick={toggleRightFullscreen}
            title={isRightFullscreen ? '恢复分栏' : '占满全屏 (中+右)'}
            aria-label={isRightFullscreen ? '恢复分栏' : '占满全屏'}
            className="rounded-lg p-1.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            {isRightFullscreen ? (
              <Minimize2 className="h-4 w-4" />
            ) : (
              <Maximize2 className="h-4 w-4" />
            )}
          </button>
          <button
            type="button"
            onClick={closeRightPanel}
            title="收起右侧面板"
            aria-label="收起右侧面板"
            className="rounded-lg p-1.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </header>

      {/* 当前激活标签内容 */}
      {activeTab.type === 'materials' && (
        <MaterialsTabContent conversationId={activeConversationId} />
      )}
      {activeTab.type === 'document' && (
        <DocumentPreviewTabContent
          conversationId={activeConversationId}
          docId={activeTab.docId}
          filename={activeTab.title}
        />
      )}
      {activeTab.type === 'quiz' && <DrillPanel quizSetId={activeTab.quizSetId} />}
    </aside>
  )
}
