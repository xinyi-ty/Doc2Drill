'use client'

import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Download,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  useExplainQuestion,
  useExportLocal,
  useQuizReviewLogs,
  useQuizSet,
  useResumeQuizSet,
  useRetryGrade,
  useSubmitAnswer,
} from '@/lib/hooks/use-workspace'
import { useWorkspaceStore } from '@/lib/stores/workspace-store'
import type { QuestionDetail } from '@/lib/types/api'

const QUESTION_TYPE_LABELS: Record<QuestionDetail['question_type'], string> = {
  single_choice: '单选题',
  multiple_choice: '多选题',
  fill_blank: '填空题',
  short_answer: '简答题',
}

export function DrillPanel({ quizSetId }: { quizSetId: string }) {
  const { activeConversationId } = useWorkspaceStore()

  const { data, isLoading } = useQuizSet(quizSetId)
  const submitAnswer = useSubmitAnswer(quizSetId)
  const retryGrade = useRetryGrade(quizSetId)
  const resumeQuiz = useResumeQuizSet(activeConversationId)
  const explainQuestion = useExplainQuestion(quizSetId)
  const exportLocal = useExportLocal(quizSetId)

  const [currentIndex, setCurrentIndex] = useState(0)
  const [drafts, setDrafts] = useState<Record<string, string | string[]>>({})
  const [exportMenuOpen, setExportMenuOpen] = useState(false)
  const [reviewLogsOpen, setReviewLogsOpen] = useState(false)
  const { data: reviewLogsData } = useQuizReviewLogs(quizSetId, reviewLogsOpen)

  useEffect(() => {
    setCurrentIndex(0)
    setDrafts({})
  }, [quizSetId])

  const questions = data?.questions ?? []
  const currentQuestion = questions[currentIndex]

  const getDraftValue = (q: QuestionDetail): string | string[] => {
    if (drafts[q.id] !== undefined) return drafts[q.id]
    if (q.attempt.user_answer !== null) return q.attempt.user_answer
    return q.question_type === 'multiple_choice' ? [] : ''
  }

  const updateDraft = (qId: string, val: string | string[]) => {
    setDrafts((prev) => ({ ...prev, [qId]: val }))
  }

  const handleSubmitAndNext = () => {
    if (!currentQuestion) return
    const answer = getDraftValue(currentQuestion)
    const isEmpty = Array.isArray(answer)
      ? answer.length === 0
      : !String(answer).trim()
    if (isEmpty) return

    // Fire-and-forget submission; immediately advance to next question (<100ms UI flow).
    submitAnswer.mutate({
      questionId: currentQuestion.id,
      userAnswer: answer,
    })
    if (currentIndex < questions.length - 1) {
      setCurrentIndex((prev) => prev + 1)
    }
  }

  const renderStatusBadge = (q: QuestionDetail) => {
    const { grading_status, verdict } = q.attempt
    if (grading_status === 'queued' || grading_status === 'grading') {
      return <Loader2 className="h-3.5 w-3.5 animate-spin text-amber-600" />
    }
    if (grading_status === 'failed') {
      return <AlertCircle className="h-3.5 w-3.5 text-rose-600" />
    }
    if (grading_status === 'graded') {
      if (verdict === 'correct') {
        return <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
      }
      if (verdict === 'partial') {
        return <Clock className="h-3.5 w-3.5 text-amber-600" />
      }
      return <AlertCircle className="h-3.5 w-3.5 text-rose-600" />
    }
    return null
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-[var(--bg-elevated)]">
      {/* 刷题次级工具条 */}
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-2">
        <div className="min-w-0">
          <div className="truncate text-xs font-medium text-[var(--text-primary)]">
            {data?.quiz_set.title ?? '加载题集中...'}
          </div>
          <p className="text-[11px] text-[var(--text-muted)]">
            {data?.quiz_set.status === 'ready' || data?.quiz_set.status === 'partial_failed'
              ? `第 ${Math.min(currentIndex + 1, questions.length)} / ${questions.length} 题`
              : data?.quiz_set.status === 'failed'
                ? '出题失败'
                : data?.quiz_set.total_batches
                  ? `Agent 2 出题中 (${data.quiz_set.completed_batches}/${data.quiz_set.total_batches} 批)...`
                  : 'Agent 2 正在后台出题...'}
          </p>
        </div>

        <div className="relative flex items-center gap-1.5">
          {data?.quiz_set && data.quiz_set.review_rejected_count > 0 && (
            <button
              type="button"
              onClick={() => setReviewLogsOpen((v) => !v)}
              title="查看质检打回与重写日志"
              className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
            >
              <ShieldCheck className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
              质检拦截 {data.quiz_set.review_rejected_count}
            </button>
          )}
          {data?.quiz_set && (
            <div className="relative">
              <button
                type="button"
                onClick={() => setExportMenuOpen((v) => !v)}
                className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
              >
                <Download className="h-3.5 w-3.5" />
                导出 MD
              </button>
              {exportMenuOpen && (
                <div className="absolute right-0 z-20 mt-1 w-44 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1 text-xs shadow-lg">
                  <a
                    href={`/api/quiz-sets/${data.quiz_set.id}/export?scope=all`}
                    onClick={() => setExportMenuOpen(false)}
                    className="block px-3 py-1.5 text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    下载全部题目 (.md)
                  </a>
                  <a
                    href={`/api/quiz-sets/${data.quiz_set.id}/export?scope=wrong`}
                    onClick={() => setExportMenuOpen(false)}
                    className="block px-3 py-1.5 text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    下载错题集 (.md)
                  </a>
                  <button
                    type="button"
                    onClick={() => {
                      setExportMenuOpen(false)
                      exportLocal.mutate('all')
                    }}
                    className="block w-full px-3 py-1.5 text-left text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    保存全部至本地目录
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setExportMenuOpen(false)
                      exportLocal.mutate('wrong')
                    }}
                    className="block w-full px-3 py-1.5 text-left text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    保存错题至本地目录
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Body */}
      {reviewLogsOpen && reviewLogsData && (
        <div className="max-h-48 overflow-y-auto border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-4 py-2.5 text-xs">
          <div className="mb-1.5 flex items-center justify-between font-medium text-[var(--text-primary)]">
            <span>
              出题质检日志（打回 {reviewLogsData.rejected_count} 次 · 丢弃{' '}
              {reviewLogsData.discarded_count} 题）
            </span>
            <button
              type="button"
              onClick={() => setReviewLogsOpen(false)}
              className="text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            >
              收起
            </button>
          </div>
          <div className="space-y-1">
            {reviewLogsData.logs
              .filter((l) => !l.passed)
              .map((l) => (
                <div
                  key={l.id}
                  className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-[11px] text-[var(--text-primary)]"
                >
                  <span className="font-medium text-[var(--status-warn)]">
                    [R{l.revision_round} · {l.action_taken}]
                  </span>{' '}
                  {l.question_stem.slice(0, 48)}... — 原因：{l.rejection_reason}
                </div>
              ))}
          </div>
        </div>
      )}
      {isLoading || (data?.quiz_set.status === 'generating' && questions.length === 0) ? (
        <div className="flex flex-1 flex-col items-center justify-center p-6 text-center text-sm text-[var(--text-secondary)]">
          <Loader2 className="mb-3 h-6 w-6 animate-spin text-[var(--text-primary)]" />
          <p>
            Agent 2 正在分批并发出题
            {data?.quiz_set.total_batches
              ? `（已完成 ${data.quiz_set.completed_batches} / ${data.quiz_set.total_batches} 批）`
              : '...'}
          </p>
          <p className="mt-1 text-xs text-slate-400">完成后将自动展示题目</p>
        </div>
      ) : data?.quiz_set.status === 'failed' && questions.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center text-sm text-rose-600">
          <AlertCircle className="h-6 w-6" />
          <p>题集生成失败：{data.quiz_set.error_message || '未知错误'}</p>
          <button
            type="button"
            onClick={() => resumeQuiz.mutate(data.quiz_set.id)}
            disabled={resumeQuiz.isPending}
            className="inline-flex items-center gap-1 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            继续生成（断点续传）
          </button>
        </div>
      ) : !currentQuestion ? (
        <div className="flex flex-1 items-center justify-center text-sm text-slate-400">
          暂无题目
        </div>
      ) : (
        <div className="flex flex-1 flex-col overflow-hidden">
          {data?.quiz_set.status === 'partial_failed' && (
            <div className="flex items-center justify-between border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-800">
              <span>{data.quiz_set.error_message || '部分批次尚未完成'}</span>
              <button
                type="button"
                onClick={() => resumeQuiz.mutate(data.quiz_set.id)}
                disabled={resumeQuiz.isPending}
                className="inline-flex items-center gap-1 rounded bg-amber-600 px-2.5 py-1 font-medium text-white hover:bg-amber-700"
              >
                <RefreshCw className="h-3 w-3" />
                继续生成
              </button>
            </div>
          )}
          {/* Question Navigator Pills */}
          <div className="flex flex-wrap gap-1.5 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-2.5">
            {questions.map((q, idx) => {
              const isCurrent = idx === currentIndex
              return (
                <button
                  key={q.id}
                  type="button"
                  onClick={() => setCurrentIndex(idx)}
                  className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs font-medium transition ${
                    isCurrent
                      ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--accent-primary)]'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
                  }`}
                >
                  <span>{idx + 1}</span>
                  {renderStatusBadge(q)}
                </button>
              )
            })}
          </div>

          {/* Active Question Card */}
          <div className="flex-1 space-y-4 overflow-y-auto p-5">
            <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-xs">
              <div className="mb-3 flex items-center justify-between">
                <span className="rounded-md bg-[var(--bg-elevated)] px-2 py-0.5 text-xs font-medium text-[var(--text-secondary)]">
                  {QUESTION_TYPE_LABELS[currentQuestion.question_type]}
                </span>
                <span className="text-xs text-[var(--text-muted)]">
                  模块：{currentQuestion.module_title}
                </span>
              </div>

              <p className="whitespace-pre-wrap text-sm leading-relaxed font-medium text-[var(--text-primary)]">
                {currentQuestion.stem}
              </p>

              {/* Answer Input Area */}
              <div className="mt-4 space-y-2">
                {currentQuestion.question_type === 'single_choice' &&
                  currentQuestion.options?.map((opt, i) => {
                    const letter = opt.trim().charAt(0) || String.fromCharCode(65 + i)
                    const selected = getDraftValue(currentQuestion) === letter
                    return (
                      <label
                        key={opt}
                        className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-3 text-sm transition ${
                          selected
                            ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--text-primary)]'
                            : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-primary)] hover:bg-[var(--bg-hover)]'
                        }`}
                      >
                        <input
                          type="radio"
                          name={`q-${currentQuestion.id}`}
                          checked={selected}
                          onChange={() => updateDraft(currentQuestion.id, letter)}
                          className="mt-0.5 accent-[var(--accent-primary)]"
                        />
                        <span>{opt}</span>
                      </label>
                    )
                  })}

                {currentQuestion.question_type === 'multiple_choice' &&
                  currentQuestion.options?.map((opt, i) => {
                    const letter = opt.trim().charAt(0) || String.fromCharCode(65 + i)
                    const rawVal = getDraftValue(currentQuestion)
                    const selectedList = Array.isArray(rawVal) ? rawVal : []
                    const checked = selectedList.includes(letter)
                    return (
                      <label
                        key={opt}
                        className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-3 text-sm transition ${
                          checked
                            ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--text-primary)]'
                            : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-primary)] hover:bg-[var(--bg-hover)]'
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => {
                            const next = checked
                              ? selectedList.filter((item) => item !== letter)
                              : [...selectedList, letter].sort()
                            updateDraft(currentQuestion.id, next)
                          }}
                          className="mt-0.5 accent-[var(--accent-primary)]"
                        />
                        <span>{opt}</span>
                      </label>
                    )
                  })}

                {currentQuestion.question_type === 'fill_blank' && (
                  <input
                    type="text"
                    value={String(getDraftValue(currentQuestion))}
                    onChange={(e) => updateDraft(currentQuestion.id, e.target.value)}
                    placeholder="请输入填空答案..."
                    className="w-full rounded-lg border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                  />
                )}

                {currentQuestion.question_type === 'short_answer' && (
                  <textarea
                    rows={4}
                    value={String(getDraftValue(currentQuestion))}
                    onChange={(e) => updateDraft(currentQuestion.id, e.target.value)}
                    placeholder="请输入你的解答要点..."
                    className="w-full rounded-lg border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-3 py-2 text-sm text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                  />
                )}
              </div>
            </div>

            {/* Async Grading Result Card */}
            {currentQuestion.attempt.grading_status !== 'unanswered' && (
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-sm text-[var(--text-primary)]">
                {(currentQuestion.attempt.grading_status === 'queued' ||
                  currentQuestion.attempt.grading_status === 'grading') && (
                  <div className="space-y-1.5">
                    {currentQuestion.attempt.verdict === 'incorrect' && (
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-rose-700">回答错误</span>
                        <span className="rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700">
                          得分：0 分
                        </span>
                      </div>
                    )}
                    <div className="flex items-center gap-2 text-amber-700">
                      <Loader2 className="h-4 w-4 animate-spin" />
                      <span>
                        {currentQuestion.attempt.verdict === 'incorrect'
                          ? 'Agent 3 正在后台异步生成错因解析，你可以先继续做下一题...'
                          : 'Agent 3 正在后台异步批改中，你可以先继续做下一题...'}
                      </span>
                    </div>
                  </div>
                )}

                {currentQuestion.attempt.grading_status === 'failed' && (
                  <div className="flex items-center justify-between gap-2 text-rose-700">
                    <span>
                      批改失败：{currentQuestion.attempt.error_message || '网络异常'}
                    </span>
                    <button
                      type="button"
                      onClick={() => retryGrade.mutate(currentQuestion.id)}
                      disabled={retryGrade.isPending}
                      className="inline-flex items-center gap-1 rounded-md border border-rose-300 px-2.5 py-1 text-xs font-medium hover:bg-rose-50"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      重新批改
                    </button>
                  </div>
                )}

                {currentQuestion.attempt.grading_status === 'graded' && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span
                        className={`font-semibold ${
                          currentQuestion.attempt.verdict === 'correct'
                            ? 'text-[var(--status-correct)]'
                            : currentQuestion.attempt.verdict === 'partial'
                              ? 'text-[var(--status-warn)]'
                              : 'text-[var(--status-error)]'
                        }`}
                      >
                        {currentQuestion.attempt.verdict === 'correct'
                          ? '回答正确'
                          : currentQuestion.attempt.verdict === 'partial'
                            ? '部分正确'
                            : '回答错误'}
                      </span>
                      <span className="tabular-nums rounded-full bg-[var(--bg-elevated)] px-2.5 py-0.5 text-xs font-medium text-[var(--text-secondary)]">
                        得分：{currentQuestion.attempt.score ?? 0} 分
                      </span>
                    </div>
                    <p className="text-[var(--text-primary)]">
                      {currentQuestion.attempt.explanation}
                    </p>
                    {currentQuestion.attempt.hit_points.length > 0 && (
                      <div className="rounded-lg bg-[var(--status-correct-soft)] px-3 py-2 text-xs text-[var(--status-correct)]">
                        <span className="font-medium">已命中要点：</span>
                        {currentQuestion.attempt.hit_points.join('；')}
                      </div>
                    )}
                    {currentQuestion.attempt.missed_points.length > 0 && (
                      <div className="rounded-lg bg-[var(--status-error-soft)] px-3 py-2 text-xs text-[var(--status-error)]">
                        <span className="font-medium">遗漏要点：</span>
                        {currentQuestion.attempt.missed_points.join('；')}
                      </div>
                    )}
                    {currentQuestion.attempt.used_tool_lookup && (
                      <div className="rounded-lg border border-[var(--accent-ref)]/30 bg-[var(--accent-ref-soft)] px-3 py-2 text-xs text-[var(--accent-ref)]">
                        <div className="flex items-center gap-1.5 font-medium">
                          <BookOpen className="h-3.5 w-3.5" />
                          Agent 3 已自主回查原始资料核实
                        </div>
                        {currentQuestion.attempt.source_citations.length > 0 && (
                          <ul className="mt-1 space-y-1 text-[11px] opacity-90">
                            {currentQuestion.attempt.source_citations.map((cit, i) => (
                              <li key={i}>
                                [{cit.filename}
                                {cit.heading_path ? ` · ${cit.heading_path}` : ''}] “
                                {cit.excerpt}”
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    )}
                    {currentQuestion.attempt.grading_source === 'local_rule' &&
                      currentQuestion.attempt.verdict === 'correct' && (
                        <div>
                          <button
                            type="button"
                            onClick={() => explainQuestion.mutate(currentQuestion.id)}
                            disabled={explainQuestion.isPending}
                            className="inline-flex items-center gap-1 rounded-md border border-[var(--accent-primary)]/40 px-2.5 py-1 text-xs font-medium text-[var(--accent-primary)] hover:bg-[var(--accent-primary-soft)]"
                          >
                            <Sparkles className="h-3 w-3" />
                            生成详细解析
                          </button>
                        </div>
                      )}
                    <div className="rounded-lg bg-[var(--bg-elevated)] px-3 py-2 text-xs text-[var(--text-secondary)]">
                      参考答案：
                      {Array.isArray(currentQuestion.correct_answer)
                        ? currentQuestion.correct_answer.join('、')
                        : String(currentQuestion.correct_answer)}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Bottom Controls */}
          <footer className="flex items-center justify-between border-t border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-3">
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={currentIndex === 0}
                onClick={() => setCurrentIndex((i) => Math.max(0, i - 1))}
                className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-40"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                上一题
              </button>
              <button
                type="button"
                disabled={currentIndex >= questions.length - 1}
                onClick={() =>
                  setCurrentIndex((i) => Math.min(questions.length - 1, i + 1))
                }
                className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-40"
              >
                下一题
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>

            <button
              type="button"
              onClick={handleSubmitAndNext}
              className="rounded-lg bg-[var(--accent-primary)] px-4 py-2 text-xs font-medium text-[var(--accent-primary-fg)] hover:bg-[var(--accent-primary-hover)]"
            >
              {currentIndex < questions.length - 1 ? '提交并下一题' : '提交作答'}
            </button>
          </footer>
        </div>
      )}
    </div>
  )
}
