'use client'

import { useQueryClient } from '@tanstack/react-query'
import { BookX, ExternalLink, Loader2, Repeat, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { MarkdownContent } from '@/components/common/MarkdownContent'
import { useChatStreamStore } from '@/features/chat'
import { useWorkspaceStore } from '@/features/workspace'
import { useConversationReview, useWeaknessProfile } from '../hooks/use-review'

interface CostReviewModalProps {
  open: boolean
  conversationId: string | null
  onClose: () => void
}

const TYPE_LABELS: Record<string, string> = {
  single_choice: '单选',
  multiple_choice: '多选',
  fill_blank: '填空',
  short_answer: '简答',
}

export function CostReviewModal({
  open,
  conversationId,
  onClose,
}: CostReviewModalProps) {
  const [moduleFilter, setModuleFilter] = useState('')
  const [typeFilter, setTypeFilter] = useState('')

  const { openQuizSet } = useWorkspaceStore()

  const { data: reviewData, isLoading: loadingReview } = useConversationReview(
    open ? conversationId : null,
    {
      module_title: moduleFilter || undefined,
      question_type: typeFilter || undefined,
    }
  )
  const queryClient = useQueryClient()
  const { data: weaknessData } = useWeaknessProfile(
    open ? conversationId : null
  )
  const isStreaming = useChatStreamStore((s) =>
    conversationId ? Boolean(s.streams[conversationId]) : false
  )
  const startStream = useChatStreamStore((s) => s.startStream)
  const { consolidationMaxQuestions, setWeaknessAdaptiveEnabled } =
    useWorkspaceStore()

  useEffect(() => {
    if (!open) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [open, onClose])

  if (!open || !conversationId) return null

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="错题本与正确率"
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[85vh] w-full max-w-3xl flex-col overflow-hidden rounded-3xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xl"
      >
        {/* 纯净错题本顶栏 */}
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-6 py-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
            <BookX className="h-4 w-4 text-[var(--text-secondary)]" />
            <span>错题本与正确率</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="rounded-full p-1.5 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* 内容区 */}
        <div className="flex-1 overflow-y-auto px-6 py-5">
          {loadingReview ? (
            <div className="flex items-center justify-center py-14 text-sm text-[var(--text-secondary)]">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              正在加载复盘数据...
            </div>
          ) : (
              <div className="space-y-6">
                {/* 薄弱点画像卡片 */}
                {weaknessData && weaknessData.total_answered > 0 && (
                  <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-4">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <h3 className="text-xs font-semibold text-[var(--text-primary)]">
                          个人薄弱点画像与自适应推荐
                        </h3>
                        <p className="mt-0.5 text-[11px] text-[var(--text-secondary)]">
                          基于 EWMA 实时掌握度与遗忘衰减，自动平衡强化、探索与复习配比
                        </p>
                      </div>
                      <button
                        type="button"
                        disabled={isStreaming}
                        onClick={() => {
                          setWeaknessAdaptiveEnabled(true)
                          void startStream({
                            conversationId,
                            message: `请根据我的个人薄弱点画像，开启 adaptive_mode=true 和 use_recommended_quota=true，自主安排不超过 ${consolidationMaxQuestions} 题的智能巩固变式题（可根据实际薄弱点数量适当少于上限；若我在本轮另有指定题数则以我的要求为准）。`,
                            useWeaknessRecommendation: true,
                            queryClient,
                          })
                          onClose()
                        }}
                        title="点击后将自动开启按薄弱点出题开关"
                        className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-[var(--accent-primary)] px-3.5 py-1.5 text-xs font-medium text-[var(--accent-primary-fg)] shadow-sm transition-colors hover:bg-[var(--accent-primary-hover)] disabled:opacity-50"
                      >
                        <Repeat className="h-3.5 w-3.5" />
                        <span>一键巩固（至多 {consolidationMaxQuestions} 题）</span>
                      </button>
                    </div>

                    {weaknessData.recommended_buckets &&
                      Object.values(weaknessData.recommended_buckets).some((v) => v > 0) && (
                        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-[11px] text-[var(--text-secondary)]">
                          <span className="font-medium text-[var(--text-primary)]">
                            推荐配比（10 题基准）：
                          </span>
                          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--status-error-soft)] px-2 py-0.5 font-medium text-[var(--status-error)] tabular-nums">
                            薄弱强化 {weaknessData.recommended_buckets.exploit ?? 0}
                          </span>
                          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--bg-elevated)] px-2 py-0.5 font-medium text-[var(--text-primary)] tabular-nums">
                            盲区探索 {weaknessData.recommended_buckets.explore ?? 0}
                          </span>
                          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--status-correct-soft)] px-2 py-0.5 font-medium text-[var(--status-correct)] tabular-nums">
                            防遗忘复习 {weaknessData.recommended_buckets.review ?? 0}
                          </span>
                        </div>
                      )}

                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {weaknessData.modules.map((wm) => {
                        const pct =
                          wm.mastery_score != null
                            ? Math.round(wm.mastery_score * 100)
                            : Math.round(wm.accuracy * 100)
                        const sharePct = Math.round((wm.recommended_share ?? 0) * 100)
                        const consecWrong = wm.consecutive_wrong ?? 0
                        return (
                          <span
                            key={wm.module_title}
                            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] ${
                              wm.mastery_level === 'weak'
                                ? 'border-[var(--status-error)]/30 bg-[var(--status-error-soft)] text-[var(--status-error)]'
                                : wm.mastery_level === 'mastered'
                                  ? 'border-[var(--status-correct)]/30 bg-[var(--status-correct-soft)] text-[var(--status-correct)]'
                                  : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)]'
                            }`}
                          >
                            <span className="font-medium">{wm.module_title}</span>
                            <span className="tabular-nums opacity-85">
                              {wm.answered_count > 0 ? `掌握 ${pct}%` : '未测'}
                              {sharePct > 0 ? ` · 推荐 ${sharePct}%` : ` · ${wm.recommended_weight}x`}
                            </span>
                            {consecWrong >= 2 && (
                              <span className="rounded-full bg-[var(--status-error)] px-1.5 py-0 text-[10px] font-medium text-white tabular-nums">
                                连错{consecWrong}
                              </span>
                            )}
                          </span>
                        )
                      })}
                    </div>

                    {weaknessData.modules.some(
                      (m) => m.mastery_level === 'weak' && m.top_missed_points.length > 0
                    ) && (
                      <div className="mt-3 rounded-xl bg-[var(--bg-surface)] px-3 py-2 text-[11px] text-[var(--text-secondary)]">
                        <span className="font-medium text-[var(--text-primary)]">
                          高频遗漏点：
                        </span>
                        {weaknessData.modules
                          .filter((m) => m.mastery_level === 'weak')
                          .flatMap((m) => m.top_missed_points)
                          .slice(0, 3)
                          .join('；')}
                      </div>
                    )}
                  </div>
                )}

                {/* 各知识模块正确率 */}
                <div>
                  <h3 className="mb-2.5 text-xs font-semibold text-[var(--text-secondary)]">
                    各知识模块正确率统计
                  </h3>
                  {!reviewData?.module_stats.length ? (
                    <p className="text-xs text-[var(--text-muted)]">
                      暂无已批改作答记录
                    </p>
                  ) : (
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                      {reviewData.module_stats.map((st) => {
                        const accPct = Math.round(st.accuracy * 100)
                        return (
                          <div
                            key={st.module_title}
                            className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5 text-xs"
                          >
                            <div className="flex items-center justify-between gap-2 font-medium text-[var(--text-primary)]">
                              <span className="truncate">{st.module_title}</span>
                              <span className="tabular-nums shrink-0">{accPct}%</span>
                            </div>
                            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                              <div
                                className="h-full rounded-full bg-[var(--accent-primary)] transition-[width]"
                                style={{ width: `${accPct}%` }}
                              />
                            </div>
                            <div className="tabular-nums mt-1.5 text-[11px] text-[var(--text-muted)]">
                              已答 {st.answered_count} 题 · 正确 {st.correct_count} 题 · 均分{' '}
                              {st.avg_score}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>

                {/* 错题筛选与列表 */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-4">
                  <h3 className="tabular-nums text-xs font-semibold text-[var(--text-secondary)]">
                    错题清单（{reviewData?.wrong_questions.length ?? 0} 题）
                  </h3>
                  <div className="flex items-center gap-2">
                    <select
                      aria-label="按模块筛选错题"
                      value={moduleFilter}
                      onChange={(e) => setModuleFilter(e.target.value)}
                      className="rounded-xl border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-2.5 py-1 text-xs text-[var(--text-primary)] focus:outline-none"
                    >
                      <option value="">全部模块</option>
                      {reviewData?.module_stats.map((st) => (
                        <option key={st.module_title} value={st.module_title}>
                          {st.module_title}
                        </option>
                      ))}
                    </select>
                    <select
                      aria-label="按题型筛选错题"
                      value={typeFilter}
                      onChange={(e) => setTypeFilter(e.target.value)}
                      className="rounded-xl border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-2.5 py-1 text-xs text-[var(--text-primary)] focus:outline-none"
                    >
                      <option value="">全部题型</option>
                      <option value="single_choice">单选</option>
                      <option value="multiple_choice">多选</option>
                      <option value="fill_blank">填空</option>
                      <option value="short_answer">简答</option>
                    </select>
                  </div>
                </div>

                {!reviewData?.wrong_questions.length ? (
                  <p className="py-6 text-center text-xs text-[var(--text-muted)]">
                    当前筛选条件下暂无错题
                  </p>
                ) : (
                  <div className="space-y-3">
                    {reviewData.wrong_questions.map((wq) => (
                      <div
                        key={wq.question_id}
                        className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-4 text-xs"
                      >
                        <div className="mb-2 flex items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="shrink-0 rounded-full bg-[var(--bg-elevated)] px-2 py-0.5 font-medium text-[var(--text-secondary)]">
                              {TYPE_LABELS[wq.question_type] ?? wq.question_type}
                            </span>
                            <span className="truncate text-[var(--text-muted)]">
                              {wq.module_title}
                            </span>
                          </div>
                          <button
                            type="button"
                            onClick={() => {
                              openQuizSet(
                                wq.quiz_set_id,
                                wq.quiz_set_title,
                                wq.question_id
                              )
                              onClose()
                            }}
                            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--accent-primary)] px-3 py-1 text-[11px] font-medium text-[var(--accent-primary-fg)] transition-colors hover:bg-[var(--accent-primary-hover)]"
                          >
                            <ExternalLink className="h-3 w-3" />
                            <span>定位重做</span>
                          </button>
                        </div>

                        <div className="font-medium text-[var(--text-primary)]">
                          <MarkdownContent content={wq.stem} compact />
                        </div>

                        <div className="mt-2.5 space-y-1.5 rounded-xl bg-[var(--bg-elevated)] p-3 text-[var(--text-secondary)]">
                          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                            <span>
                              你的作答：
                              <span className="font-medium text-[var(--status-error)]">
                                {Array.isArray(wq.user_answer)
                                  ? wq.user_answer.join('、')
                                  : String(wq.user_answer ?? '未作答')}
                              </span>
                            </span>
                            <span className="flex items-baseline gap-1">
                              标准答案：
                              <span className="font-medium text-[var(--status-correct)]">
                                <MarkdownContent
                                  compact
                                  content={
                                    Array.isArray(wq.correct_answer)
                                      ? wq.correct_answer.join('、')
                                      : String(wq.correct_answer)
                                  }
                                />
                              </span>
                            </span>
                          </div>
                          {wq.explanation && (
                            <div className="border-t border-[var(--border-subtle)] pt-1.5">
                              <MarkdownContent
                                compact
                                content={`解析：${wq.explanation}`}
                              />
                            </div>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
        </div>
      </div>
    </div>
  )
}
