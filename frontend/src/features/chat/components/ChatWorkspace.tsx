'use client'

import { useQueryClient } from '@tanstack/react-query'
import {
  ArrowUp,
  BookMarked,
  BookX,
  Check,
  Copy,
  FileUp,
  ImagePlus,
  Loader2,
  PanelLeftOpen,
  PanelRight,
  Plus,
  RefreshCw,
  Sparkles,
  Square,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { MarkdownContent } from '@/components/common/MarkdownContent'
import { QuizSetBadgeIcon } from '@/components/common/QuizSetBadgeIcon'
import { useResumeQuizSet } from '@/features/drill'
import {
  CostReviewModal,
  UsageStatsModal,
  useConversationUsage,
} from '@/features/review'
import {
  useConversationDetail,
  useCreateConversation,
  useUploadDocuments,
  useWorkspaceStore,
} from '@/features/workspace'
import { useCopyFeedback } from '@/lib/hooks/use-copy-feedback'
import type { ContextUsage, DocumentRole } from '@/types/api'
import { useChatStreamStore } from '../stores/chat-stream-store'
import { ToolTraceTimeline } from './ToolTraceTimeline'

interface ChatWorkspaceProps {
  conversationId: string | null
}

const ACCEPTED_EXTENSIONS = new Set(['.txt', '.md', '.pdf', '.docx', '.pptx'])
const MAX_CHAT_IMAGES = 4
const MAX_CHAT_IMAGE_BYTES = 5 * 1024 * 1024

interface PendingChatImage {
  id: string
  name: string
  dataUrl: string
}

function readImageAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result ?? ''))
    reader.onerror = () => reject(new Error(`读取图片 ${file.name} 失败`))
    reader.readAsDataURL(file)
  })
}

function isSupportedFile(file: File): boolean {
  const idx = file.name.lastIndexOf('.')
  if (idx < 0) return false
  return ACCEPTED_EXTENSIONS.has(file.name.slice(idx).toLowerCase())
}

function CopyMessageButton({ content }: { content: string }) {
  const { copied, copy } = useCopyFeedback()

  return (
    <button
      type="button"
      onClick={() => void copy(content)}
      title={copied ? '已复制' : '复制回复'}
      aria-label="复制回复"
      className="mt-1.5 inline-flex items-center gap-1 rounded-md p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
    >
      {copied ? (
        <Check className="h-3.5 w-3.5" />
      ) : (
        <Copy className="h-3.5 w-3.5" />
      )}
    </button>
  )
}

function ContextRingIndicator({
  contextUsage,
}: {
  contextUsage?: ContextUsage | null
}) {
  const usedTokens = contextUsage?.used_tokens ?? 0
  const maxTokens = contextUsage?.max_tokens ?? 8000
  const ratio = contextUsage?.usage_ratio ?? 0
  const pct = Math.min(100, Math.max(0, Math.round(ratio * 100)))
  const r = 6.5
  const circumference = 2 * Math.PI * r
  const offset = circumference * (1 - pct / 100)
  const isRed = pct >= 80
  const isYellow = pct >= 50 && pct < 80

  return (
    <div className="group/ctx relative flex items-center">
      <div
        aria-label={`对话上下文占用 ${pct}%（${usedTokens} / ${maxTokens} tokens）`}
        className={`inline-flex h-7 cursor-default items-center gap-1 rounded-full px-1.5 text-[11px] font-medium tabular-nums transition-colors select-none hover:bg-[var(--bg-hover)] ${
          isRed
            ? 'text-[var(--status-error)]'
            : isYellow
              ? 'text-amber-500 dark:text-amber-400'
              : 'text-[var(--text-secondary)]'
        }`}
      >
        <svg viewBox="0 0 18 18" className="h-3.5 w-3.5 -rotate-90" aria-hidden="true">
          <circle
            cx="9"
            cy="9"
            r={r}
            fill="none"
            stroke="var(--border-strong)"
            strokeWidth="2"
          />
          <circle
            cx="9"
            cy="9"
            r={r}
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={offset}
          />
        </svg>
        <span>{pct}%</span>
      </div>

      <div className="pointer-events-none absolute bottom-full left-0 z-20 mb-2 w-64 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-[11px] leading-relaxed text-[var(--text-primary)] opacity-0 shadow-md transition-opacity group-hover/ctx:opacity-100">
        <div className="flex items-center justify-between font-medium">
          <span>对话上下文水位</span>
          <span className="tabular-nums">{pct}%</span>
        </div>
        <div className="mt-0.5 text-[var(--text-secondary)] tabular-nums">
          约 {usedTokens.toLocaleString()} / {maxTokens.toLocaleString()} tokens（{contextUsage?.uncompacted_messages ?? 0} 条未压缩消息）
        </div>
        <div className="mt-1 border-t border-[var(--border-subtle)] pt-1 text-[var(--text-muted)]">
          {contextUsage?.has_summary
            ? '已生成早期对话压缩摘要，达 100% 自动续压'
            : '未达 100% 时仅追加不改前缀以保持缓存命中'}
        </div>
      </div>
    </div>
  )
}

function CacheRingButton({
  cacheHitRate,
  estimatedCost,
  onClick,
}: {
  cacheHitRate: number
  estimatedCost: number
  onClick: () => void
}) {
  const pct = Math.min(100, Math.max(0, Math.round(cacheHitRate * 1000) / 10))
  const r = 7
  const circumference = 2 * Math.PI * r
  const offset = circumference * (1 - pct / 100)

  return (
    <div className="group/cache relative flex items-center">
      <button
        type="button"
        onClick={onClick}
        aria-label={`成本与缓存统计（实时缓存命中率 ${pct.toFixed(1)}%）`}
        className="inline-flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
      >
        <svg viewBox="0 0 20 20" className="h-4 w-4 -rotate-90" aria-hidden="true">
          <circle
            cx="10"
            cy="10"
            r={r}
            fill="none"
            stroke="var(--border-strong)"
            strokeWidth="2.2"
          />
          <circle
            cx="10"
            cy="10"
            r={r}
            fill="none"
            stroke="currentColor"
            strokeWidth="2.2"
            strokeLinecap="round"
            strokeDasharray={circumference}
            strokeDashoffset={offset}
          />
        </svg>
      </button>

      {/* Hover 实时缓存命中率提示 */}
      <div className="pointer-events-none absolute right-0 bottom-full z-20 mb-2 w-max rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-[11px] whitespace-nowrap text-[var(--text-primary)] opacity-0 shadow-md transition-opacity group-hover/cache:opacity-100">
        <span className="text-[var(--text-secondary)]">缓存命中率 </span>
        <span className="tabular-nums font-semibold">{pct.toFixed(1)}%</span>
        <span className="text-[var(--text-muted)]"> · 费用 {estimatedCost.toFixed(4)}</span>
      </div>
    </div>
  )
}

export function ChatWorkspace({ conversationId }: ChatWorkspaceProps) {
  const queryClient = useQueryClient()
  const { data: detail, isLoading } = useConversationDetail(conversationId)
  const { data: usageData } = useConversationUsage(conversationId)
  const createConv = useCreateConversation()
  const uploadDocs = useUploadDocuments(conversationId)
  const resumeQuiz = useResumeQuizSet(conversationId)
  const activeStream = useChatStreamStore((s) =>
    conversationId ? s.streams[conversationId] ?? null : null
  )
  const startStream = useChatStreamStore((s) => s.startStream)
  const abortStream = useChatStreamStore((s) => s.abortStream)

  const {
    activeRightTabId,
    isSidebarCollapsed,
    weaknessAdaptiveEnabled,
    setActiveConversationId,
    openMaterialsTab,
    openQuizSet,
    closeRightTab,
    toggleSidebarCollapsed,
    setWeaknessAdaptiveEnabled,
    toggleWeaknessAdaptive,
  } = useWorkspaceStore()

  const [input, setInput] = useState('')
  const [reviewOpen, setReviewOpen] = useState(false)
  const [usageOpen, setUsageOpen] = useState(false)
  const [isCreatingPending, setIsCreatingPending] = useState(false)
  const [isDragOver, setIsDragOver] = useState(false)
  const [pendingDropFiles, setPendingDropFiles] = useState<File[] | null>(null)
  const [pendingImages, setPendingImages] = useState<PendingChatImage[]>([])

  const dragCounterRef = useRef(0)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const studyFileInputRef = useRef<HTMLInputElement>(null)
  const refFileInputRef = useRef<HTMLInputElement>(null)
  const chatImageInputRef = useRef<HTMLInputElement>(null)
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const isNearBottomRef = useRef(true)
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 140)}px`
  }, [input, conversationId])

  useEffect(() => {
    if (!pendingDropFiles) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPendingDropFiles(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [pendingDropFiles])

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

  const appendChatImages = async (files: File[]) => {
    const imageFiles = files.filter((f) => f.type.startsWith('image/'))
    if (imageFiles.length === 0) return

    const remaining = MAX_CHAT_IMAGES - pendingImages.length
    if (remaining <= 0) {
      toast.error(`单次最多上传 ${MAX_CHAT_IMAGES} 张图片`)
      return
    }
    const accepted: PendingChatImage[] = []
    for (const file of imageFiles.slice(0, remaining)) {
      if (file.size > MAX_CHAT_IMAGE_BYTES) {
        toast.error(`图片 ${file.name} 超过 5MB 限制`)
        continue
      }
      try {
        const dataUrl = await readImageAsDataUrl(file)
        accepted.push({
          id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          name: file.name || '粘贴图片.png',
          dataUrl,
        })
      } catch {
        toast.error(`读取图片 ${file.name} 失败`)
      }
    }
    if (imageFiles.length > remaining) {
      toast.error(`单次最多附带 ${MAX_CHAT_IMAGES} 张图片，已截取前 ${remaining} 张`)
    }
    if (accepted.length > 0) {
      setPendingImages((prev) => [...prev, ...accepted])
    }
  }

  const handleChatImagesChange = async (
    e: React.ChangeEvent<HTMLInputElement>
  ) => {
    const selected = Array.from(e.target.files ?? [])
    e.target.value = ''
    await appendChatImages(selected)
  }

  const handlePaste = async (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = Array.from(e.clipboardData?.items ?? [])
    const imageFiles = items
      .filter((item) => item.type.startsWith('image/'))
      .map((item) => item.getAsFile())
      .filter((f): f is File => f !== null)
    if (imageFiles.length > 0) {
      e.preventDefault()
      await appendChatImages(imageFiles)
    }
  }

  const handleSend = async () => {
    const text = input.trim()
    if (
      (!text && pendingImages.length === 0) ||
      isPlanning ||
      isStreaming ||
      isCreatingPending
    ) {
      return
    }
    const submittedImages = pendingImages
    const imagesToSend = submittedImages.map((img) => img.dataUrl)
    setInput('')
    setPendingImages([])
    const fallbackTitle = text ? text.slice(0, 24) : '图片提问'
    let targetId: string
    const restoreComposer = () => {
      setInput((prev) => (prev ? prev : text))
      setPendingImages((prev) => (prev.length > 0 ? prev : submittedImages))
    }
    try {
      targetId = await ensureConversationId(fallbackTitle)
    } catch {
      restoreComposer()
      return
    }
    isNearBottomRef.current = true
    const wantsWeaknessInChat = /(薄弱|错题|弱项|自适应|针对性巩固)/.test(text)
    const effectiveWeakness = weaknessAdaptiveEnabled || wantsWeaknessInChat
    if (!weaknessAdaptiveEnabled && wantsWeaknessInChat) {
      setWeaknessAdaptiveEnabled(true)
    }
    void startStream({
      conversationId: targetId,
      message: text,
      images: imagesToSend,
      useWeaknessRecommendation: effectiveWeakness,
      queryClient,
      onErrorRestore: restoreComposer,
    })
  }

  const uploadSelectedFiles = async (selected: File[], docRole: DocumentRole) => {
    if (selected.length === 0 || isPlanning || uploadDocs.isPending || isCreatingPending) return
    const firstTitle =
      selected[0].name.replace(/\.[^.]+$/, '').slice(0, 24) || '新对话'
    const targetId = await ensureConversationId(firstTitle)
    uploadDocs.mutate({
      files: selected,
      docRole,
      targetConversationId: targetId,
    })
  }

  const handleFilesChange = async (
    e: React.ChangeEvent<HTMLInputElement>,
    docRole: DocumentRole
  ) => {
    const selected = Array.from(e.target.files ?? [])
    e.target.value = ''
    await uploadSelectedFiles(selected, docRole)
  }

  const handleDragEnter = (e: React.DragEvent<HTMLElement>) => {
    if (!e.dataTransfer?.types?.includes('Files')) return
    e.preventDefault()
    dragCounterRef.current += 1
    setIsDragOver(true)
  }

  const handleDragOver = (e: React.DragEvent<HTMLElement>) => {
    if (!e.dataTransfer?.types?.includes('Files')) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'copy'
  }

  const handleDragLeave = (e: React.DragEvent<HTMLElement>) => {
    if (!e.dataTransfer?.types?.includes('Files')) return
    e.preventDefault()
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) {
      setIsDragOver(false)
    }
  }

  const handleDrop = (e: React.DragEvent<HTMLElement>) => {
    if (!e.dataTransfer?.types?.includes('Files')) return
    e.preventDefault()
    dragCounterRef.current = 0
    setIsDragOver(false)
    if (isPlanning || uploadDocs.isPending || isCreatingPending) {
      return
    }

    const dropped = Array.from(e.dataTransfer.files ?? []).filter(isSupportedFile)
    if (dropped.length === 0) {
      toast.error('仅支持 .pdf / .docx / .pptx / .md / .txt 格式文件')
      return
    }
    setPendingDropFiles(dropped)
  }

  const handleConfirmDrop = async (docRole: DocumentRole) => {
    if (!pendingDropFiles) return
    const files = pendingDropFiles
    setPendingDropFiles(null)
    await uploadSelectedFiles(files, docRole)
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

  const isPlanning = detail?.conversation.planning_status === 'planning'
  const isStreaming = activeStream !== null
  const hasComposerContent =
    input.trim().length > 0 || pendingImages.length > 0
  const isBusy =
    isPlanning || uploadDocs.isPending || isStreaming || isCreatingPending

  const serverMessages = detail?.messages ?? []

  useEffect(() => {
    if (isNearBottomRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: isStreaming ? 'auto' : 'smooth' })
    }
  }, [
    serverMessages.length,
    activeStream?.tempUserMsgId,
    activeStream?.steps.length,
    activeStream?.streamingContent,
    isPlanning,
    uploadDocs.isPending,
    isStreaming,
  ])

  const handleScrollMessages = () => {
    const el = scrollContainerRef.current
    if (!el) return
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight
    isNearBottomRef.current = distance < 120
  }

  const composerCard = (
    <div className="mx-auto w-full max-w-3xl rounded-[24px] border border-[var(--border-strong)] bg-[var(--bg-surface)] px-4 pt-2.5 pb-2 shadow-[0_2px_16px_rgba(0,0,0,0.045)]">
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
      <input
        ref={chatImageInputRef}
        type="file"
        multiple
        accept="image/png,image/jpeg,image/webp"
        onChange={handleChatImagesChange}
        className="hidden"
      />

      {pendingImages.length > 0 && (
        <div className="mb-2 flex flex-wrap items-center gap-2">
          {pendingImages.map((img) => (
            <div
              key={img.id}
              className="group relative h-12 w-12 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]"
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={img.dataUrl}
                alt={img.name}
                className="h-full w-full object-cover"
              />
              <button
                type="button"
                onClick={() =>
                  setPendingImages((prev) =>
                    prev.filter((item) => item.id !== img.id)
                  )
                }
                aria-label={`移除图片 ${img.name}`}
                className="absolute top-0.5 right-0.5 inline-flex h-4 w-4 items-center justify-center rounded-full bg-black/65 text-white opacity-90 transition-opacity hover:bg-black"
              >
                <X className="h-2.5 w-2.5" />
              </button>
            </div>
          ))}
        </div>
      )}

      <textarea
        ref={textareaRef}
        rows={1}
        value={input}
        onChange={(e) => setInput(e.target.value)}
        onPaste={handlePaste}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            handleSend()
          }
        }}
        placeholder={
          isPlanning
            ? '正在后台解析与规划资料，完成后即可提问或出题...'
            : '提问资料内容、粘贴图片，或让 Agent 出题...'
        }
        className="max-h-[140px] min-h-[26px] w-full resize-none bg-transparent text-sm leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
      />

      <div className="mt-1.5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => studyFileInputRef.current?.click()}
            disabled={isPlanning || uploadDocs.isPending || isCreatingPending}
            title={
              isPlanning
                ? '正在后台规划资料，完成后可继续上传'
                : '上传学习资料（支持 PDF / DOCX / PPTX / MD / TXT 多选）'
            }
            aria-label="上传学习资料"
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Plus className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => refFileInputRef.current?.click()}
            disabled={isPlanning || uploadDocs.isPending || isCreatingPending}
            title={
              isPlanning
                ? '正在后台规划资料，完成后可继续上传'
                : '上传参考题库（历史真题/课后题，用于对齐出题风格并查重避雷）'
            }
            aria-label="上传参考题库"
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--accent-ref)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            <BookMarked className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => chatImageInputRef.current?.click()}
            disabled={isPlanning || isStreaming || isCreatingPending}
            title={
              isPlanning
                ? '正在后台规划资料，完成后可继续提问'
                : '上传图片提问（支持 PNG / JPG / WEBP，也可直接 Ctrl+V 粘贴截图）'
            }
            aria-label="上传图片提问"
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ImagePlus className="h-4 w-4" />
          </button>
          <ContextRingIndicator contextUsage={detail?.context_usage} />
          <button
            type="button"
            role="switch"
            aria-checked={weaknessAdaptiveEnabled}
            onClick={toggleWeaknessAdaptive}
            title={
              weaknessAdaptiveEnabled
                ? '已开启：出题时优先强化薄弱点（点击可切换为正常均衡出题）'
                : '已关闭：出题时按各模块正常比例均衡出题（作答错题仍会记入权重）'
            }
            className={`inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[11px] font-medium transition-colors ${
              weaknessAdaptiveEnabled
                ? 'border-[var(--accent-primary)]/30 bg-[var(--accent-primary)]/10 text-[var(--text-primary)]'
                : 'border-[var(--border-subtle)] bg-transparent text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-secondary)]'
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                weaknessAdaptiveEnabled
                  ? 'bg-[var(--accent-primary)]'
                  : 'bg-[var(--text-muted)]'
              }`}
            />
            <span>薄弱点出题</span>
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          {conversationId && (
            <CacheRingButton
              cacheHitRate={usageData?.cache_hit_rate ?? 0}
              estimatedCost={usageData?.estimated_cost ?? 0}
              onClick={() => setUsageOpen(true)}
            />
          )}
          <button
            type="button"
            onClick={
              isStreaming
                ? () => conversationId && abortStream(conversationId)
                : handleSend
            }
            disabled={isStreaming ? false : !hasComposerContent || isBusy}
            aria-label={isStreaming ? '停止生成' : '发送消息'}
            title={
              isStreaming
                ? '停止生成'
                : isPlanning
                  ? '正在后台规划资料，请稍候...'
                  : '发送 (Enter)'
            }
            className={`inline-flex h-7 w-7 items-center justify-center rounded-full transition-colors disabled:cursor-not-allowed ${
              isStreaming || (hasComposerContent && !isBusy)
                ? 'bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:bg-[var(--accent-primary-hover)]'
                : 'bg-[var(--bg-active)] text-[var(--text-muted)]'
            }`}
          >
            {isStreaming ? (
              <Square className="h-3 w-3 fill-current" />
            ) : (
              <ArrowUp className="h-3.5 w-3.5" />
            )}
          </button>
        </div>
      </div>
    </div>
  )

  return (
    <section
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
      className="relative flex h-full min-w-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]"
    >
      {/* 拖拽文件遮罩层 */}
      {isDragOver && (
        <div className="pointer-events-none absolute inset-3 z-30 flex items-center justify-center rounded-3xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-canvas)]/85 backdrop-blur-sm">
          <div className="flex flex-col items-center gap-2 text-center">
            <div className="rounded-2xl bg-[var(--bg-elevated)] p-3 text-[var(--text-primary)]">
              <FileUp className="h-6 w-6" />
            </div>
            <p className="text-sm font-medium text-[var(--text-primary)]">
              松手添加文件
            </p>
            <p className="text-xs text-[var(--text-muted)]">
              支持 .pdf / .docx / .pptx / .md / .txt
            </p>
          </div>
        </div>
      )}

      {/* Codex 风格无分割线柔和渐变顶部栏（纯透明度渐隐，避免高斯模糊糊字） */}
      <header className="pointer-events-none absolute inset-x-0 top-0 z-10 flex h-14 items-start justify-between gap-3 bg-gradient-to-b from-[var(--bg-canvas)] from-45% via-[var(--bg-canvas)]/65 via-75% to-transparent px-4 pt-2.5">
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
              title="错题本与正确率"
              aria-label="错题本与正确率"
              className="rounded-lg p-1.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            >
              <BookX className="h-4 w-4" />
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

      {/* 无对话草稿态：居中启动页 */}
      {!conversationId ? (
        <div className="flex flex-1 flex-col items-center justify-center px-4 pb-12">
          <h2 className="mb-7 text-center text-[28px] font-semibold tracking-tight text-[var(--text-primary)]">
            我们要干什么？
          </h2>
          {composerCard}
        </div>
      ) : (
        <>
          {/* 滚动条直通到底的主画布（底部悬浮输入框不打断滚动轨道） */}
          <div
            ref={scrollContainerRef}
            onScroll={handleScrollMessages}
            className="flex-1 overflow-y-auto px-4 pt-14 pb-28"
          >
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-5">
              {isLoading && serverMessages.length === 0 && !activeStream ? (
                <div className="flex items-center justify-center py-12 text-sm text-[var(--text-secondary)]">
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  正在加载对话记录...
                </div>
              ) : serverMessages.length === 0 && !activeStream ? (
                <div className="py-20 text-center">
                  <p className="text-lg font-medium text-[var(--text-primary)]">
                    我们要干什么？
                  </p>
                  <p className="mt-1.5 text-xs text-[var(--text-muted)]">
                    拖入文件或点击左下角图标上传资料，也可以直接提问与出题
                  </p>
                </div>
              ) : (
                serverMessages.map((msg) => {
                  const isUser = msg.role === 'user'
                  const quizSet = msg.quiz_set_id
                    ? quizSetMap.get(msg.quiz_set_id)
                    : undefined
                  const quizTabId = msg.quiz_set_id ? `quiz:${msg.quiz_set_id}` : null
                  const batchPct =
                    quizSet && quizSet.total_batches > 0
                      ? Math.min(
                          100,
                          Math.round(
                            (quizSet.completed_batches / quizSet.total_batches) * 100
                          )
                        )
                      : 0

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
                        {msg.image_urls && msg.image_urls.length > 0 && (
                          <div
                            className={`flex flex-wrap gap-2 ${
                              msg.content.trim().length > 0 ? 'mb-2' : ''
                            }`}
                          >
                            {msg.image_urls.map((imgUrl, idx) => (
                              <a
                                key={`${msg.id}-img-${idx}`}
                                href={imgUrl}
                                target="_blank"
                                rel="noreferrer"
                                className="block overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] transition-opacity hover:opacity-90"
                              >
                                {/* eslint-disable-next-line @next/next/no-img-element */}
                                <img
                                  src={imgUrl}
                                  alt={`上传图片 ${idx + 1}`}
                                  className="max-h-48 max-w-[240px] object-contain"
                                />
                              </a>
                            ))}
                          </div>
                        )}
                        {!isUser && msg.tool_trace && msg.tool_trace.length > 0 && (
                          <ToolTraceTimeline steps={msg.tool_trace} isLive={false} />
                        )}
                        {msg.content.trim().length > 0 && (
                          <MarkdownContent content={msg.content} />
                        )}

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
                                <QuizSetBadgeIcon className="h-9 w-9 shrink-0" />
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

                            {quizSet?.recommendation_note && (
                              <div className="mt-2.5 flex items-start gap-1.5 rounded-xl bg-[var(--bg-elevated)] px-2.5 py-1.5 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                                <Sparkles className="mt-0.5 h-3 w-3 shrink-0 text-[var(--accent-primary)]" />
                                <span>{quizSet.recommendation_note}</span>
                              </div>
                            )}

                            {quizSet?.status === 'generating' &&
                              quizSet.total_batches > 0 && (
                                <div className="mt-3 h-0.5 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                                  <div
                                    style={{ width: `${batchPct}%` }}
                                    className="h-full rounded-full bg-[var(--accent-primary)] transition-[width]"
                                  />
                                </div>
                              )}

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

                        {!isUser && <CopyMessageButton content={msg.content} />}
                      </div>
                    </div>
                  )
                })
              )}

              {activeStream && (
                <>
                  <div className="flex justify-end">
                    <div className="max-w-[82%] rounded-2xl bg-[var(--bg-elevated)] px-4 py-2.5 text-sm leading-relaxed text-[var(--text-primary)]">
                      {activeStream.userImages.length > 0 && (
                        <div
                          className={`flex flex-wrap gap-2 ${
                            activeStream.userContent.trim().length > 0 ? 'mb-2' : ''
                          }`}
                        >
                          {activeStream.userImages.map((imgUrl, idx) => (
                            <div
                              key={`${activeStream.tempUserMsgId}-img-${idx}`}
                              className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]"
                            >
                              {/* eslint-disable-next-line @next/next/no-img-element */}
                              <img
                                src={imgUrl}
                                alt={`上传图片 ${idx + 1}`}
                                className="max-h-48 max-w-[240px] object-contain"
                              />
                            </div>
                          ))}
                        </div>
                      )}
                      {activeStream.userContent.trim().length > 0 && (
                        <MarkdownContent content={activeStream.userContent} />
                      )}
                    </div>
                  </div>

                  <div className="flex justify-start">
                    <div className="w-full text-sm leading-relaxed text-[var(--text-primary)]">
                      <ToolTraceTimeline
                        steps={activeStream.steps}
                        statusLabel={activeStream.statusLabel}
                        isLive={true}
                      />
                      {activeStream.streamingContent.length > 0 ? (
                        <div>
                          <MarkdownContent content={activeStream.streamingContent} />
                          <span
                            aria-hidden="true"
                            className="ml-0.5 inline-block h-3.5 w-1.5 animate-pulse rounded-xs bg-[var(--text-muted)] align-middle"
                          />
                        </div>
                      ) : (
                        activeStream.steps.length === 0 &&
                        !activeStream.statusLabel && (
                          <div className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                            <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--text-primary)]" />
                            <span>正在思考...</span>
                          </div>
                        )
                      )}
                    </div>
                  </div>
                </>
              )}

              {(isPlanning || uploadDocs.isPending) && (
                <div className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--text-primary)]" />
                  <span>
                    {uploadDocs.isPending
                      ? '正在解析文件并由 Agent 1 进行模块规划...'
                      : '正在后台规划知识模块...'}
                  </span>
                </div>
              )}
              <div ref={bottomRef} />
            </div>
          </div>

          {/* 底部悬浮渐变托底输入框（保证右侧滚动条直达底边） */}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 bg-gradient-to-t from-[var(--bg-canvas)] via-[var(--bg-canvas)]/95 to-transparent px-4 pt-5 pb-4">
            <div className="pointer-events-auto">{composerCard}</div>
          </div>
        </>
      )}

      {/* 拖拽文件角色选择弹窗 */}
      {pendingDropFiles && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
          onClick={() => setPendingDropFiles(null)}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="drop-role-title"
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md rounded-3xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-xl"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3
                  id="drop-role-title"
                  className="text-base font-semibold text-[var(--text-primary)]"
                >
                  选择文件用途
                </h3>
                <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                  已捕获 {pendingDropFiles.length} 个文件，请选择上传角色
                </p>
              </div>
              <button
                type="button"
                onClick={() => setPendingDropFiles(null)}
                aria-label="关闭"
                className="rounded-full p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="mt-4 max-h-36 space-y-1.5 overflow-y-auto">
              {pendingDropFiles.map((file) => (
                <div
                  key={`${file.name}-${file.size}`}
                  className="truncate rounded-xl bg-[var(--bg-elevated)] px-3 py-2 text-xs text-[var(--text-primary)]"
                >
                  {file.name}
                </div>
              ))}
            </div>

            <div className="mt-5 flex flex-wrap justify-end gap-2">
              <button
                type="button"
                onClick={() => setPendingDropFiles(null)}
                className="rounded-full border border-[var(--border-subtle)] px-4 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                取消
              </button>
              <button
                type="button"
                onClick={() => handleConfirmDrop('reference_bank')}
                className="rounded-full border border-[var(--border-strong)] px-4 py-1.5 text-xs font-medium text-[var(--accent-ref)] transition-colors hover:bg-[var(--accent-ref-soft)]"
              >
                作为参考题库
              </button>
              <button
                type="button"
                onClick={() => handleConfirmDrop('study_material')}
                className="rounded-full bg-[var(--accent-primary)] px-4 py-1.5 text-xs font-medium text-[var(--accent-primary-fg)] transition-colors hover:bg-[var(--accent-primary-hover)]"
              >
                作为学习资料
              </button>
            </div>
          </div>
        </div>
      )}

      <CostReviewModal
        open={reviewOpen}
        conversationId={conversationId}
        onClose={() => setReviewOpen(false)}
      />

      <UsageStatsModal
        open={usageOpen}
        conversationId={conversationId}
        onClose={() => setUsageOpen(false)}
      />
    </section>
  )
}
