'use client'

import { BarChart3, BookX, ExternalLink, Loader2, Sparkles, X } from 'lucide-react'
import { useState } from 'react'
import {
  useConversationReview,
  useConversationUsage,
  useSendChatMessage,
  useWeaknessProfile,
} from '@/lib/hooks/use-workspace'
import { useWorkspaceStore } from '@/lib/stores/workspace-store'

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
  const [tab, setTab] = useState<'review' | 'usage'>('review')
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
  const { data: usageData, isLoading: loadingUsage } = useConversationUsage(
    open ? conversationId : null
  )
  const { data: weaknessData } = useWeaknessProfile(
    open ? conversationId : null
  )
  const sendChat = useSendChatMessage(conversationId)

  if (!open || !conversationId) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4 backdrop-blur-xs">
      <div className="flex max-h-[85vh] w-full max-w-3xl flex-col rounded-xl border border-slate-200 bg-white shadow-xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setTab('review')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
                tab === 'review'
                  ? 'bg-teal-600 text-white'
                  : 'text-slate-600 hover:bg-slate-100'
              }`}
            >
              <BookX className="h-3.5 w-3.5" />
              错题本与正确率
            </button>
            <button
              type="button"
              onClick={() => setTab('usage')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
                tab === 'usage'
                  ? 'bg-teal-600 text-white'
                  : 'text-slate-600 hover:bg-slate-100'
              }`}
            >
              <BarChart3 className="h-3.5 w-3.5" />
              成本与缓存统计
            </button>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5">
          {tab === 'review' ? (
            loadingReview ? (
              <div className="flex items-center justify-center py-12 text-sm text-slate-400">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                正在加载复盘数据...
              </div>
            ) : (
              <div className="space-y-5">
                {/* Weakness Profile & Adaptive Quiz */}
                {weaknessData && weaknessData.total_answered > 0 && (
                  <div className="rounded-xl border border-teal-200 bg-teal-50/50 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="text-xs font-semibold text-teal-900">
                          个人薄弱点画像与自适应补题
                        </h3>
                        <p className="text-[11px] text-teal-700">
                          Agent 1 将依据下方掌握度与高频遗漏点自动提高薄弱模块出题权重
                        </p>
                      </div>
                      <button
                        type="button"
                        disabled={sendChat.isPending}
                        onClick={() => {
                          sendChat.mutate({
                            message:
                              '请根据我的个人薄弱点画像，针对低正确率模块和高频遗漏考点生成 15 道自适应强化变式题（包含单选、填空和简答）。',
                          })
                          onClose()
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-700 disabled:opacity-50"
                      >
                        <Sparkles className="h-3.5 w-3.5" />
                        针对薄弱点出 15 题
                      </button>
                    </div>
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      {weaknessData.modules.map((wm) => (
                        <span
                          key={wm.module_title}
                          className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] ${
                            wm.mastery_level === 'weak'
                              ? 'border-rose-200 bg-rose-50 text-rose-700'
                              : wm.mastery_level === 'mastered'
                                ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                                : 'border-slate-200 bg-white text-slate-700'
                          }`}
                        >
                          <span>{wm.module_title}</span>
                          <span className="opacity-75">
                            ({wm.answered_count > 0 ? `${Math.round(wm.accuracy * 100)}%` : '未测'} · 权重 {wm.recommended_weight}x)
                          </span>
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Module Stats */}
                <div>
                  <h3 className="mb-2 text-xs font-semibold text-slate-700">
                    各知识模块正确率统计
                  </h3>
                  {!reviewData?.module_stats.length ? (
                    <p className="text-xs text-slate-400">暂无已批改作答记录</p>
                  ) : (
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      {reviewData.module_stats.map((st) => (
                        <div
                          key={st.module_title}
                          className="rounded-lg border border-slate-200 p-3 text-xs"
                        >
                          <div className="flex items-center justify-between font-medium text-slate-800">
                            <span className="truncate">{st.module_title}</span>
                            <span className="text-teal-700">
                              {Math.round(st.accuracy * 100)}%
                            </span>
                          </div>
                          <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                            <div
                              className="h-full bg-teal-600"
                              style={{ width: `${Math.round(st.accuracy * 100)}%` }}
                            />
                          </div>
                          <div className="mt-1 text-[11px] text-slate-500">
                            已答 {st.answered_count} 题 · 正确 {st.correct_count} 题 · 均分{' '}
                            {st.avg_score}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {/* Filters */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-4">
                  <h3 className="text-xs font-semibold text-slate-700">
                    错题清单（{reviewData?.wrong_questions.length ?? 0} 题）
                  </h3>
                  <div className="flex items-center gap-2">
                    <select
                      value={moduleFilter}
                      onChange={(e) => setModuleFilter(e.target.value)}
                      className="rounded-md border border-slate-300 px-2 py-1 text-xs"
                    >
                      <option value="">全部模块</option>
                      {reviewData?.module_stats.map((st) => (
                        <option key={st.module_title} value={st.module_title}>
                          {st.module_title}
                        </option>
                      ))}
                    </select>
                    <select
                      value={typeFilter}
                      onChange={(e) => setTypeFilter(e.target.value)}
                      className="rounded-md border border-slate-300 px-2 py-1 text-xs"
                    >
                      <option value="">全部题型</option>
                      <option value="single_choice">单选</option>
                      <option value="multiple_choice">多选</option>
                      <option value="fill_blank">填空</option>
                      <option value="short_answer">简答</option>
                    </select>
                  </div>
                </div>

                {/* Wrong Questions */}
                {!reviewData?.wrong_questions.length ? (
                  <p className="py-6 text-center text-xs text-slate-400">
                    当前筛选条件下暂无错题
                  </p>
                ) : (
                  <div className="space-y-3">
                    {reviewData.wrong_questions.map((wq) => (
                      <div
                        key={wq.question_id}
                        className="rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 text-xs"
                      >
                        <div className="mb-1.5 flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5">
                            <span className="rounded bg-slate-200 px-1.5 py-0.5 font-medium text-slate-700">
                              {TYPE_LABELS[wq.question_type] ?? wq.question_type}
                            </span>
                            <span className="text-slate-500">{wq.module_title}</span>
                          </div>
                          <button
                            type="button"
                            onClick={() => {
                              openQuizSet(wq.quiz_set_id)
                              onClose()
                            }}
                            className="inline-flex items-center gap-1 rounded bg-teal-600 px-2 py-1 text-[11px] font-medium text-white hover:bg-teal-700"
                          >
                            <ExternalLink className="h-3 w-3" />
                            定位重做
                          </button>
                        </div>
                        <p className="font-medium text-slate-900">{wq.stem}</p>
                        <div className="mt-2 space-y-1 text-slate-600">
                          <div>
                            你的作答：
                            <span className="text-rose-700">
                              {Array.isArray(wq.user_answer)
                                ? wq.user_answer.join('、')
                                : String(wq.user_answer ?? '未作答')}
                            </span>
                            {' · '}标准答案：
                            <span className="text-emerald-700">
                              {Array.isArray(wq.correct_answer)
                                ? wq.correct_answer.join('、')
                                : String(wq.correct_answer)}
                            </span>
                          </div>
                          {wq.explanation && (
                            <div className="text-slate-600">解析：{wq.explanation}</div>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )
          ) : loadingUsage ? (
            <div className="flex items-center justify-center py-12 text-sm text-slate-400">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              正在统计 Token 与费用...
            </div>
          ) : (
            <div className="space-y-5">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-lg border border-slate-200 p-3">
                  <div className="text-[11px] text-slate-500">总调用次数</div>
                  <div className="mt-1 text-lg font-semibold text-slate-900">
                    {usageData?.total_calls ?? 0}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-3">
                  <div className="text-[11px] text-slate-500">输入 / 缓存命中</div>
                  <div className="mt-1 text-sm font-semibold text-slate-900">
                    {(usageData?.input_tokens ?? 0).toLocaleString()} /{' '}
                    <span className="text-teal-700">
                      {(usageData?.cached_tokens ?? 0).toLocaleString()}
                    </span>
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-3">
                  <div className="text-[11px] text-slate-500">缓存命中率</div>
                  <div className="mt-1 text-lg font-semibold text-teal-700">
                    {((usageData?.cache_hit_rate ?? 0) * 100).toFixed(1)}%
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-3">
                  <div className="text-[11px] text-slate-500">估算费用</div>
                  <div className="mt-1 text-lg font-semibold text-slate-900">
                    {(usageData?.estimated_cost ?? 0).toFixed(4)}
                  </div>
                </div>
              </div>

              <div>
                <h3 className="mb-2 text-xs font-semibold text-slate-700">
                  分 Agent 角色消耗明细
                </h3>
                {!usageData?.by_role.length ? (
                  <p className="text-xs text-slate-400">暂无调用记录</p>
                ) : (
                  <table className="w-full border-collapse text-left text-xs">
                    <thead>
                      <tr className="border-b border-slate-200 text-slate-500">
                        <th className="py-2">角色</th>
                        <th className="py-2">调用次数</th>
                        <th className="py-2">Input Tokens</th>
                        <th className="py-2">Cached Tokens</th>
                        <th className="py-2">Output Tokens</th>
                        <th className="py-2">估算费用</th>
                      </tr>
                    </thead>
                    <tbody>
                      {usageData.by_role.map((row) => (
                        <tr key={row.agent_role} className="border-b border-slate-100">
                          <td className="py-2 font-mono font-medium text-slate-800">
                            {row.agent_role}
                          </td>
                          <td className="py-2">{row.calls}</td>
                          <td className="py-2">{row.input_tokens.toLocaleString()}</td>
                          <td className="py-2 text-teal-700">
                            {row.cached_tokens.toLocaleString()}
                          </td>
                          <td className="py-2">{row.output_tokens.toLocaleString()}</td>
                          <td className="py-2">{row.estimated_cost.toFixed(4)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
