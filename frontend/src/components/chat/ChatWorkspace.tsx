'use client'

import {
  BarChart3,
  BookMarked,
  BookOpen,
  ChevronDown,
  ChevronUp,
  FileText,
  Layers,
  Loader2,
  Paperclip,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { CostReviewModal } from '@/components/review/CostReviewModal'
import {
  useConversationDetail,
  useDeleteDocument,
  useReplanModules,
  useResumeQuizSet,
  useSendChatMessage,
  useSettings,
  useUploadDocuments,
} from '@/lib/hooks/use-workspace'
import { useWorkspaceStore } from '@/lib/stores/workspace-store'
import type { DocumentRole } from '@/lib/types/api'

interface ChatWorkspaceProps {
  conversationId: string | null
  onCreateConversation: () => void
}

export function ChatWorkspace({
  conversationId,
  onCreateConversation,
}: ChatWorkspaceProps) {
  const { data: detail, isLoading } = useConversationDetail(conversationId)
  const { data: settings } = useSettings()
  const uploadDocs = useUploadDocuments(conversationId)
  const deleteDoc = useDeleteDocument(conversationId)
  const replanModules = useReplanModules(conversationId)
  const sendMessage = useSendChatMessage(conversationId)
  const resumeQuiz = useResumeQuizSet(conversationId)

  const {
    activeQuizSetId,
    openQuizSet,
    isModulesExpanded,
    toggleModulesExpanded,
  } = useWorkspaceStore()

  const [input, setInput] = useState('')
  const [reviewOpen, setReviewOpen] = useState(false)
  const studyFileInputRef = useRef<HTMLInputElement>(null)
  const refFileInputRef = useRef<HTMLInputElement>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [detail?.messages.length])

  if (!conversationId) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center bg-white px-6 text-center">
        <div className="mb-4 rounded-2xl bg-teal-50 p-4 text-teal-700">
          <BookOpen className="h-8 w-8" />
        </div>
        <h2 className="mb-2 text-xl font-semibold text-slate-900">
          欢迎使用 DOC2Drill 对话式刷题工作台
        </h2>
        <p className="mb-6 max-w-md text-sm text-slate-500">
          每个对话都是一个独立的学习空间。你可以上传 .txt / .md 资料，查看 Agent 1
          划分的知识模块，随时答疑或要求生成题集并在右侧分栏无阻塞刷题。
        </p>
        <button
          type="button"
          onClick={onCreateConversation}
          className="rounded-lg bg-teal-600 px-5 py-2.5 text-sm font-medium text-white hover:bg-teal-700"
        >
          新建学习对话
        </button>
      </div>
    )
  }

  const handleSend = () => {
    const text = input.trim()
    if (!text || sendMessage.isPending) return
    setInput('')
    sendMessage.mutate(text)
  }

  const handleFilesChange = (
    e: React.ChangeEvent<HTMLInputElement>,
    docRole: DocumentRole
  ) => {
    const selected = Array.from(e.target.files ?? [])
    if (selected.length === 0) return
    uploadDocs.mutate({ files: selected, docRole })
    e.target.value = ''
  }

  const maxChars = settings?.max_conversation_chars ?? 250000

  const quizSetMap = new Map(
    (detail?.quiz_sets ?? []).map((qs) => [qs.id, qs])
  )

  return (
    <section className="flex h-full min-w-0 flex-1 flex-col bg-white">
      {/* Top Knowledge Modules & Documents Bar */}
      <header className="border-b border-slate-200 bg-slate-50/80 px-4 py-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <Layers className="h-4 w-4 shrink-0 text-teal-600" />
            <span className="truncate text-sm font-medium text-slate-800">
              {detail?.conversation.title ?? '加载中...'}
            </span>
            {detail && (
              <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-xs text-slate-600">
                {detail.documents.length} 份文件 · {detail.total_char_count.toLocaleString()} /{' '}
                {maxChars.toLocaleString()} 字 · {detail.modules.length} 个模块
              </span>
            )}
            {detail?.conversation.planning_status === 'planning' && (
              <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800">
                <Loader2 className="h-3 w-3 animate-spin" />
                模块规划中...
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={() => setReviewOpen(true)}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <BarChart3 className="h-3.5 w-3.5 text-teal-600" />
              成本与复盘
            </button>
            <button
              type="button"
              onClick={toggleModulesExpanded}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-slate-600 hover:bg-slate-200/60"
            >
              {isModulesExpanded ? (
                <>
                  收起分批 <ChevronUp className="h-3.5 w-3.5" />
                </>
              ) : (
                <>
                  展开分批 <ChevronDown className="h-3.5 w-3.5" />
                </>
              )}
            </button>
          </div>
        </div>

        {isModulesExpanded && detail && (
          <div className="mt-2.5 space-y-2">
            {/* Uploaded Documents */}
            <div className="flex flex-wrap items-center gap-1.5">
              {detail.documents.length === 0 ? (
                <span className="text-xs text-slate-400">
                  暂未上传资料（支持 .pdf / .docx / .pptx / .md / .txt，可批量上传）
                </span>
              ) : (
                detail.documents.map((doc) => (
                  <span
                    key={doc.id}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs ${
                      doc.doc_role === 'reference_bank'
                        ? 'border-indigo-200 bg-indigo-50/70 text-indigo-800'
                        : 'border-slate-200 bg-white text-slate-700'
                    }`}
                  >
                    <FileText className="h-3.5 w-3.5 shrink-0 opacity-70" />
                    {doc.doc_role === 'reference_bank' && (
                      <span className="rounded bg-indigo-600 px-1 py-0.5 text-[10px] text-white">
                        参考题库
                      </span>
                    )}
                    <span className="max-w-44 truncate">{doc.filename}</span>
                    <span className="opacity-60">({doc.char_count}字)</span>
                    <button
                      type="button"
                      onClick={() => deleteDoc.mutate(doc.id)}
                      disabled={deleteDoc.isPending}
                      title="删除文件"
                      className="rounded p-0.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-40"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </span>
                ))
              )}
            </div>

            {detail.reference_profile && (
              <div className="rounded-lg border border-indigo-100 bg-indigo-50/50 px-3 py-1.5 text-xs text-indigo-900">
                <span className="font-medium">参考题库风格：</span>
                {detail.reference_profile.style_summary}
              </div>
            )}

            {detail.conversation.planning_status === 'failed' && (
              <div className="flex items-center justify-between rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-700">
                <span className="truncate">
                  模块规划失败：{detail.conversation.planning_error || '未知错误'}
                </span>
                <button
                  type="button"
                  onClick={() => replanModules.mutate()}
                  disabled={replanModules.isPending}
                  className="inline-flex shrink-0 items-center gap-1 rounded bg-rose-600 px-2 py-0.5 font-medium text-white hover:bg-rose-700 disabled:opacity-50"
                >
                  <RefreshCw className="h-3 w-3" />
                  重新规划
                </button>
              </div>
            )}

            {/* Agent 1 Knowledge Modules */}
            {detail.modules.length > 0 && (
              <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
                {detail.modules.map((mod, idx) => (
                  <div
                    key={mod.id}
                    className="rounded-lg border border-teal-100 bg-teal-50/50 px-2.5 py-1.5"
                  >
                    <div className="flex items-center gap-1.5 text-xs font-medium text-teal-900">
                      <span className="rounded bg-teal-600 px-1.5 py-0.5 text-[10px] text-white">
                        M{idx + 1}
                      </span>
                      <span className="truncate">{mod.title}</span>
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-[11px] text-slate-600">
                      {mod.summary}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </header>

      {/* Message Stream */}
      <div className="flex-1 space-y-4 overflow-y-auto px-4 py-5">
        {isLoading ? (
          <div className="flex items-center justify-center py-12 text-sm text-slate-400">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            正在加载对话记录...
          </div>
        ) : detail && detail.messages.length === 0 ? (
          <div className="mx-auto max-w-lg rounded-xl border border-dashed border-slate-200 bg-slate-50/70 p-6 text-center text-sm text-slate-500">
            先上传一份学习资料，然后你可以直接提问知识点、要求删除某份文件，或者说：
            <p className="mt-2 font-medium text-teal-700">
              “帮我根据当前资料出 15 道题，包含单选、填空和简答”
            </p>
          </div>
        ) : (
          detail?.messages.map((msg) => {
            const isUser = msg.role === 'user'
            const quizSet = msg.quiz_set_id
              ? quizSetMap.get(msg.quiz_set_id)
              : undefined

            return (
              <div
                key={msg.id}
                className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}
              >
                <div
                  className={`max-w-2xl rounded-2xl px-4 py-3 text-sm ${
                    isUser
                      ? 'bg-slate-900 text-white'
                      : 'border border-slate-200 bg-slate-50 text-slate-800'
                  }`}
                >
                  <div className="prose prose-sm max-w-none prose-slate">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>
                      {msg.content}
                    </ReactMarkdown>
                  </div>

                  {msg.message_type === 'quiz_card' && msg.quiz_set_id && (
                    <div
                      className={`mt-3 rounded-xl border p-3 transition ${
                        activeQuizSetId === msg.quiz_set_id
                          ? 'border-teal-500 bg-teal-50'
                          : 'border-slate-200 bg-white hover:border-teal-400 hover:bg-teal-50/40'
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => openQuizSet(msg.quiz_set_id!)}
                        className="flex w-full items-center justify-between gap-3 text-left"
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <div className="rounded-lg bg-teal-600 p-2 text-white">
                            <Sparkles className="h-4 w-4" />
                          </div>
                          <div className="min-w-0">
                            <div className="truncate font-medium text-slate-900">
                              {quizSet?.title ?? '练习题集'}
                            </div>
                            <div className="text-xs text-slate-500">
                              {quizSet?.status === 'generating' && quizSet.total_batches > 0
                                ? `已入库 ${quizSet.total_count} 题 · 批次 ${quizSet.completed_batches}/${quizSet.total_batches}`
                                : `共 ${quizSet?.total_count ?? '?'} 题 · 点击在右侧展开刷题`}
                            </div>
                          </div>
                        </div>
                        <span
                          className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-medium ${
                            quizSet?.status === 'ready'
                              ? 'bg-emerald-100 text-emerald-700'
                              : quizSet?.status === 'partial_failed'
                                ? 'bg-amber-100 text-amber-800'
                                : quizSet?.status === 'failed'
                                  ? 'bg-rose-100 text-rose-700'
                                  : 'bg-amber-100 text-amber-700'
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
                        <div className="mt-2 flex items-center justify-between border-t border-slate-100 pt-2 text-xs text-slate-600">
                          <span className="truncate">
                            {quizSet.error_message || '部分批次未完成'}
                          </span>
                          <button
                            type="button"
                            onClick={() => resumeQuiz.mutate(quizSet.id)}
                            disabled={resumeQuiz.isPending}
                            className="inline-flex shrink-0 items-center gap-1 rounded-md bg-amber-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-50"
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

        {(uploadDocs.isPending || deleteDoc.isPending || sendMessage.isPending) && (
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />
            <span>
              {uploadDocs.isPending
                ? '正在解析文件并由 Agent 1 进行两阶段模块规划...'
                : deleteDoc.isPending
                  ? '正在移除资料并重规划模块...'
                  : 'Agent 1 正在思考...'}
            </span>
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      {/* Input Area */}
      <footer className="border-t border-slate-200 bg-white p-3">
        <div className="mx-auto flex max-w-3xl items-end gap-1.5 rounded-xl border border-slate-300 bg-slate-50/50 p-2 focus-within:border-teal-600 focus-within:bg-white">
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
          <button
            type="button"
            onClick={() => studyFileInputRef.current?.click()}
            disabled={uploadDocs.isPending}
            title="上传学习资料（支持 PDF / DOCX / PPTX / MD / TXT 多选）"
            className="rounded-lg p-2 text-slate-500 hover:bg-slate-200/70 hover:text-slate-800 disabled:opacity-40"
          >
            <Paperclip className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => refFileInputRef.current?.click()}
            disabled={uploadDocs.isPending}
            title="上传参考题库（历史真题/课后题，用于对齐出题风格并查重避雷）"
            className="rounded-lg p-2 text-indigo-500 hover:bg-indigo-100/70 hover:text-indigo-700 disabled:opacity-40"
          >
            <BookMarked className="h-4 w-4" />
          </button>

          <textarea
            rows={1}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                handleSend()
              }
            }}
            placeholder="提问资料内容、要求删除某份文件，或让 Agent 出题（Enter 发送，Shift+Enter 换行）"
            className="max-h-36 min-h-9 flex-1 resize-none bg-transparent py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
          />

          <button
            type="button"
            onClick={handleSend}
            disabled={!input.trim() || sendMessage.isPending}
            className="rounded-lg bg-teal-600 p-2 text-white hover:bg-teal-700 disabled:opacity-40"
          >
            <Send className="h-4 w-4" />
          </button>
        </div>
      </footer>

      <CostReviewModal
        open={reviewOpen}
        conversationId={conversationId}
        onClose={() => setReviewOpen(false)}
      />
    </section>
  )
}
