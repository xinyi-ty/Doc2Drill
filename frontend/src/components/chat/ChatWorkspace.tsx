'use client'

import {
  ArrowUp,
  BarChart3,
  BookMarked,
  Loader2,
  PanelLeftOpen,
  PanelRight,
  Plus,
  RefreshCw,
  Sparkles,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { CostReviewModal } from '@/components/review/CostReviewModal'
import {
  useConversationDetail,
  useCreateConversation,
  useResumeQuizSet,
  useSendChatMessage,
  useUploadDocuments,
} from '@/lib/hooks/use-workspace'
import { useWorkspaceStore } from '@/lib/stores/workspace-store'
import type { DocumentRole } from '@/lib/types/api'

interface ChatWorkspaceProps {
  conversationId: string | null
}

export function ChatWorkspace({ conversationId }: ChatWorkspaceProps) {
  const { data: detail, isLoading } = useConversationDetail(conversationId)
  const createConv = useCreateConversation()
  const uploadDocs = useUploadDocuments(conversationId)
  const sendMessage = useSendChatMessage(conversationId)
  const resumeQuiz = useResumeQuizSet(conversationId)

  const {
    activeRightTabId,
    isSidebarCollapsed,
    setActiveConversationId,
    openMaterialsTab,
    openQuizSet,
    closeRightTab,
    toggleSidebarCollapsed,
  } = useWorkspaceStore()

  const [input, setInput] = useState('')
  const [reviewOpen, setReviewOpen] = useState(false)
  const [isCreatingPending, setIsCreatingPending] = useState(false)
  const studyFileInputRef = useRef<HTMLInputElement>(null)
  const refFileInputRef = useRef<HTMLInputElement>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [detail?.messages.length])

  const ensureConversationId = async (fallbackTitle: string): Promise<string> => {
    if (conversationId) return conversationId
    setIsCreatingPending(true)
    try {
      const created = await createConv.mutateAsync(fallbackTitle)
      setActiveConversationId(created.id)
      return created.id
    } finally {
      setIsCreatingPending(false)
    }
  }

  const handleSend = async () => {
    const text = input.trim()
    if (!text || sendMessage.isPending || isCreatingPending) return
    setInput('')
    const targetId = await ensureConversationId(text.slice(0, 24))
    sendMessage.mutate({ message: text, targetConversationId: targetId })
  }

  const handleFilesChange = async (
    e: React.ChangeEvent<HTMLInputElement>,
    docRole: DocumentRole
  ) => {
    const selected = Array.from(e.target.files ?? [])
    e.target.value = ''
    if (selected.length === 0 || uploadDocs.isPending || isCreatingPending) return
    const firstTitle = selected[0].name.replace(/\.[^.]+$/, '').slice(0, 24) || '新对话'
    const targetId = await ensureConversationId(firstTitle)
    uploadDocs.mutate({ files: selected, docRole, targetConversationId: targetId })
  }

  const handleToggleMaterials = () => {
    if (activeRightTabId === 'materials') {
      closeRightTab('materials')
    } else {
      openMaterialsTab()
    }
  }

  const quizSetMap = new Map(
    (detail?.quiz_sets ?? []).map((qs) => [qs.id, qs])
  )

  const hasTyped = input.trim().length > 0
  const isBusy =
    uploadDocs.isPending || sendMessage.isPending || isCreatingPending

  const composerCard = (
    <div className="mx-auto w-full max-w-[68ch] rounded-[28px] border border-[var(--border-strong)] bg-[var(--bg-surface)] px-4 pt-3.5 pb-2.5 shadow-[0_2px_16px_rgba(0,0,0,0.045)]">
      <input
        ref={studyFileInputRef}
        type="file"
        multiple
        accept=".txt,.md,.pdf,.docx,.pptx"
        onChange={(e) => handleFilesChange(e, 'study_material')}
        className="hidden"
      />
      <input
        ref={refFileInputRef}
        type="file"
        multiple
        accept=".txt,.md,.pdf,.docx,.pptx"
        onChange={(e) => handleFilesChange(e, 'reference_bank')}
        className="hidden"
      />

      <textarea
        rows={conversationId ? 2 : 1}
        value={input}
        onChange={(e) => setInput(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            handleSend()
          }
        }}
        placeholder="提问资料内容，或让 Agent 出题..."
        className="max-h-40 min-h-[36px] w-full resize-none bg-transparent text-sm leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
      />

      <div className="mt-2 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => studyFileInputRef.current?.click()}
            disabled={uploadDocs.isPending || isCreatingPending}
            title="上传学习资料（支持 PDF / DOCX / PPTX / MD / TXT 多选）"
            aria-label="上传学习资料"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-40"
          >
            <Plus className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => refFileInputRef.current?.click()}
            disabled={uploadDocs.isPending || isCreatingPending}
            title="上传参考题库（历史真题/课后题，用于对齐出题风格并查重避雷）"
            aria-label="上传参考题库"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--accent-ref)] disabled:opacity-40"
          >
            <BookMarked className="h-4 w-4" />
          </button>
        </div>

        <button
          type="button"
          onClick={handleSend}
          disabled={!hasTyped || isBusy}
          aria-label="发送消息"
          title="发送 (Enter)"
          className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-colors ${
            hasTyped && !isBusy
              ? 'bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:bg-[var(--accent-primary-hover)]'
              : 'bg-[var(--bg-active)] text-[var(--text-muted)]'
          }`}
        >
          <ArrowUp className="h-4 w-4" />
        </button>
      </div>
    </div>
  )

  return (
    <section className="relative flex h-full min-w-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      {/* Codex 风格无分割线微虚化顶部栏（纯图标入口） */}
      <header className="pointer-events-none absolute inset-x-0 top-0 z-10 flex h-12 items-center justify-between gap-3 bg-gradient-to-b from-[var(--bg-canvas)] via-[var(--bg-canvas)]/90 to-transparent px-4 backdrop-blur-[4px]">
        <div className="pointer-events-auto flex min-w-0 items-center gap-2">
          {isSidebarCollapsed && (
            <button
              type="button"
              onClick={toggleSidebarCollapsed}
              title="展开侧栏 ([)"
              aria-label="展开侧栏"
              className="rounded-lg p-1.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            >
              <PanelLeftOpen className="h-4 w-4" />
            </button>
          )}
          {conversationId && (
            <h1 className="truncate text-sm font-medium text-[var(--text-primary)]">
              {detail?.conversation.title ?? '加载中...'}
            </h1>
          )}
          {detail?.conversation.planning_status === 'planning' && (
            <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--status-warn-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--status-warn)]">
              <Loader2 className="h-3 w-3 animate-spin" />
              规划中
            </span>
          )}
          {detail?.conversation.planning_status === 'failed' && (
            <span
              className="h-2 w-2 shrink-0 rounded-full bg-[var(--status-error)]"
              title="模块规划失败，点击右上角查看资料与模块"
            />
          )}
        </div>

        {conversationId && (
          <div className="pointer-events-auto flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={() => setReviewOpen(true)}
              title="成本与复盘"
              aria-label="成本与复盘"
              className="rounded-lg p-1.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            >
              <BarChart3 className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={handleToggleMaterials}
              title="资料与模块（在右侧栏打开）"
              aria-label="资料与模块"
              className={`rounded-lg p-1.5 transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] ${
                activeRightTabId === 'materials'
                  ? 'bg-[var(--bg-active)] text-[var(--text-primary)]'
                  : 'text-[var(--text-secondary)]'
              }`}
            >
              <PanelRight className="h-4 w-4" />
            </button>
          </div>
        )}
      </header>

      {/* 无对话草稿态：居中 Codex 启动页（图 8） */}
      {!conversationId ? (
        <div className="flex flex-1 flex-col items-center justify-center px-4 pb-12">
          <h2 className="mb-7 text-center text-[28px] font-semibold tracking-tight text-[var(--text-primary)]">
            我们要干什么？
          </h2>
          {composerCard}
        </div>
      ) : (
        <>
          {/* 对话流主滚动画布（顶部留出 header 虚化过渡空间） */}
          <div className="flex-1 overflow-y-auto px-4 pt-14 pb-4">
            <div className="mx-auto flex w-full max-w-[68ch] flex-col gap-5">
              {isLoading ? (
                <div className="flex items-center justify-center py-12 text-sm text-[var(--text-secondary)]">
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  正在加载对话记录...
                </div>
              ) : detail && detail.messages.length === 0 ? (
                <div className="py-20 text-center">
                  <p className="text-lg font-medium text-[var(--text-primary)]">
                    我们要干什么？
                  </p>
                  <p className="mt-1.5 text-xs text-[var(--text-muted)]">
                    点击左下角图标上传学习资料或参考题库，或直接提问与出题
                  </p>
                </div>
              ) : (
                detail?.messages.map((msg) => {
                  const isUser = msg.role === 'user'
                  const quizSet = msg.quiz_set_id
                    ? quizSetMap.get(msg.quiz_set_id)
                    : undefined
                  const quizTabId = msg.quiz_set_id ? `quiz:${msg.quiz_set_id}` : null

                  return (
                    <div
                      key={msg.id}
                      className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}
                    >
                      <div
                        className={`text-sm leading-relaxed ${
                          isUser
                            ? 'max-w-[82%] rounded-2xl bg-[var(--bg-elevated)] px-4 py-2.5 text-[var(--text-primary)]'
                            : 'w-full text-[var(--text-primary)]'
                        }`}
                      >
                        <div className="prose prose-sm max-w-none text-inherit dark:prose-invert">
                          <ReactMarkdown remarkPlugins={[remarkGfm]}>
                            {msg.content}
                          </ReactMarkdown>
                        </div>

                        {msg.message_type === 'quiz_card' && msg.quiz_set_id && (
                          <div
                            className={`mt-3 rounded-2xl border p-3.5 transition-colors ${
                              activeRightTabId === quizTabId
                                ? 'border-[var(--border-strong)] bg-[var(--bg-elevated)]'
                                : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)] hover:bg-[var(--bg-hover)]'
                            }`}
                          >
                            <button
                              type="button"
                              onClick={() => openQuizSet(msg.quiz_set_id!, quizSet?.title)}
                              className="flex w-full items-center justify-between gap-3 text-left"
                            >
                              <div className="flex min-w-0 items-center gap-3">
                                <div className="rounded-xl bg-[var(--accent-primary)] p-2 text-[var(--accent-primary-fg)]">
                                  <Sparkles className="h-4 w-4" />
                                </div>
                                <div className="min-w-0">
                                  <div className="truncate font-medium text-[var(--text-primary)]">
                                    {quizSet?.title ?? '练习题集'}
                                  </div>
                                  <div className="tabular-nums text-xs text-[var(--text-secondary)]">
                                    {quizSet?.status === 'generating' &&
                                    quizSet.total_batches > 0
                                      ? `已入库 ${quizSet.total_count} 题 · 批次 ${quizSet.completed_batches}/${quizSet.total_batches}`
                                      : `共 ${quizSet?.total_count ?? '?'} 题 · 点击在右侧展开刷题`}
                                  </div>
                                </div>
                              </div>
                              <span
                                className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-medium ${
                                  quizSet?.status === 'ready'
                                    ? 'bg-[var(--status-correct-soft)] text-[var(--status-correct)]'
                                    : quizSet?.status === 'failed'
                                      ? 'bg-[var(--status-error-soft)] text-[var(--status-error)]'
                                      : 'bg-[var(--status-warn-soft)] text-[var(--status-warn)]'
                                }`}
                              >
                                {quizSet?.status === 'ready'
                                  ? '已就绪'
                                  : quizSet?.status === 'partial_failed'
                                    ? '部分完成'
                                    : quizSet?.status === 'failed'
                                      ? '生成失败'
                                      : '出题中...'}
                              </span>
                            </button>

                            {(quizSet?.status === 'partial_failed' ||
                              quizSet?.status === 'failed') && (
                              <div className="mt-2.5 flex items-center justify-between border-t border-[var(--border-subtle)] pt-2 text-xs text-[var(--text-secondary)]">
                                <span className="truncate">
                                  {quizSet.error_message || '部分批次未完成'}
                                </span>
                                <button
                                  type="button"
                                  onClick={() => resumeQuiz.mutate(quizSet.id)}
                                  disabled={resumeQuiz.isPending}
                                  className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--status-warn)] px-3 py-1 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                                >
                                  <RefreshCw className="h-3 w-3" />
                                  继续生成
                                </button>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  )
                })
              )}

              {isBusy && (
                <div className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--text-primary)]" />
                  <span>
                    {uploadDocs.isPending
                      ? '正在解析文件并由 Agent 1 进行模块规划...'
                      : '正在思考...'}
                  </span>
                </div>
              )}
              <div ref={bottomRef} />
            </div>
          </div>

          {/* 底部悬浮输入框 */}
          <footer className="shrink-0 bg-[var(--bg-canvas)] px-4 pt-1 pb-4">
            {composerCard}
          </footer>
        </>
      )}

      <CostReviewModal
        open={reviewOpen}
        conversationId={conversationId}
        onClose={() => setReviewOpen(false)}
      />
    </section>
  )
}
