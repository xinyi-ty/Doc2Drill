'use client'

import {
  AlertCircle,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  CornerDownLeft,
  Download,
  LayoutGrid,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  XCircle,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { MarkdownContent } from '@/components/common/MarkdownContent'
import { useQuizReviewLogs } from '@/features/review'
import { useWorkspaceStore } from '@/features/workspace'
import type { QuestionDetail } from '@/types/api'
import {
  useExplainQuestion,
  useExportLocal,
  useQuizSet,
  useResumeQuizSet,
  useRetryGrade,
  useSubmitAnswer,
} from '../hooks/use-drill'

const QUESTION_TYPE_LABELS: Record<QuestionDetail['question_type'], string> = {
  single_choice: '单选题',
  multiple_choice: '多选题',
  fill_blank: '填空题',
  short_answer: '简答题',
}

function parseOption(rawOpt: string, index: number): { letter: string; body: string } {
  const trimmed = rawOpt.trim()
  const match = /^([A-Z])[\.\、\:\)\s]+([\s\S]*)$/.exec(trimmed)
  if (match) {
    return {
      letter: match[1],
      body: match[2].trim() || trimmed,
    }
  }
  return {
    letter: trimmed.charAt(0) || String.fromCharCode(65 + index),
    body: trimmed,
  }
}

export function DrillPanel({ quizSetId }: { quizSetId: string }) {
  const {
    activeConversationId,
    activeRightTabId,
    pendingJumpTarget,
    clearPendingJumpTarget,
    toggleRightFullscreen,
  } = useWorkspaceStore()

  const { data, isLoading } = useQuizSet(quizSetId)
  const submitAnswer = useSubmitAnswer(quizSetId)
  const retryGrade = useRetryGrade(quizSetId)
  const resumeQuiz = useResumeQuizSet(activeConversationId)
  const explainQuestion = useExplainQuestion(quizSetId)
  const exportLocal = useExportLocal(quizSetId)

  const [currentIndex, setCurrentIndex] = useState(0)
  const [drafts, setDrafts] = useState<Record<string, string | string[]>>({})
  const [isGridExpanded, setIsGridExpanded] = useState(false)
  const [exportMenuOpen, setExportMenuOpen] = useState(false)
  const [reviewLogsOpen, setReviewLogsOpen] = useState(false)
  const [expandedCitations, setExpandedCitations] = useState<Record<string, boolean>>({})

  const { data: reviewLogsData } = useQuizReviewLogs(quizSetId, reviewLogsOpen)
  const pillRefs = useRef<Record<number, HTMLButtonElement | null>>({})

  useEffect(() => {
    setDrafts({})
    setIsGridExpanded(false)
    setExportMenuOpen(false)
    setReviewLogsOpen(false)
    if (useWorkspaceStore.getState().pendingJumpTarget?.quizSetId !== quizSetId) {
      setCurrentIndex(0)
    }
  }, [quizSetId])

  const questions = useMemo(() => data?.questions ?? [], [data?.questions])
  const currentQuestion = questions[currentIndex]

  useEffect(() => {
    if (!pendingJumpTarget || pendingJumpTarget.quizSetId !== quizSetId) return
    if (questions.length === 0) return
    const targetIdx = questions.findIndex((q) => q.id === pendingJumpTarget.questionId)
    if (targetIdx >= 0) {
      setCurrentIndex(targetIdx)
    }
    clearPendingJumpTarget()
  }, [clearPendingJumpTarget, pendingJumpTarget, questions, quizSetId])

  useEffect(() => {
    if (isGridExpanded) return
    pillRefs.current[currentIndex]?.scrollIntoView({
      behavior: 'smooth',
      inline: 'center',
      block: 'nearest',
    })
  }, [currentIndex, isGridExpanded])

  const getDraftValue = useCallback(
    (q: QuestionDetail): string | string[] => {
      if (drafts[q.id] !== undefined) return drafts[q.id]
      if (q.attempt.user_answer !== null) return q.attempt.user_answer
      return q.question_type === 'multiple_choice' ? [] : ''
    },
    [drafts]
  )

  const updateDraft = useCallback((qId: string, val: string | string[]) => {
    setDrafts((prev) => ({ ...prev, [qId]: val }))
  }, [])

  const handleSubmitAndNext = useCallback(() => {
    if (!currentQuestion) return
    const answer = getDraftValue(currentQuestion)
    const isEmpty = Array.isArray(answer)
      ? answer.length === 0
      : !String(answer).trim()
    if (isEmpty) return

    // Fire-and-forget submission; advance immediately for zero-latency drill flow.
    submitAnswer.mutate({
      questionId: currentQuestion.id,
      userAnswer: answer,
    })
    if (currentIndex < questions.length - 1) {
      setCurrentIndex((prev) => prev + 1)
    }
  }, [currentIndex, currentQuestion, getDraftValue, questions.length, submitAnswer])

  // 键盘心流快捷键：1-4 / A-D 选答案、Enter / Ctrl+Enter 提交、←/→ 切题、F 全屏
  useEffect(() => {
    if (activeRightTabId !== `quiz:${quizSetId}`) return

    const handleKeyDown = (e: KeyboardEvent) => {
      if (document.querySelector('[role="dialog"]')) return

      const target = e.target as HTMLElement | null
      const isTyping =
        target?.tagName === 'INPUT' ||
        target?.tagName === 'TEXTAREA' ||
        target?.tagName === 'SELECT' ||
        Boolean(target?.isContentEditable)

      if (isTyping) {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
          e.preventDefault()
          handleSubmitAndNext()
        }
        return
      }

      if (e.ctrlKey || e.metaKey || e.altKey) return

      if (e.key === 'ArrowLeft') {
        e.preventDefault()
        setCurrentIndex((i) => Math.max(0, i - 1))
        return
      }
      if (e.key === 'ArrowRight') {
        e.preventDefault()
        setCurrentIndex((i) => Math.min(Math.max(0, questions.length - 1), i + 1))
        return
      }
      if (e.key === 'Enter') {
        e.preventDefault()
        handleSubmitAndNext()
        return
      }
      if (e.key.toLowerCase() === 'f') {
        e.preventDefault()
        toggleRightFullscreen()
        return
      }

      if (!currentQuestion?.options?.length) return
      let optIdx = -1
      if (/^[1-9]$/.test(e.key)) {
        optIdx = Number(e.key) - 1
      } else if (/^[a-z]$/i.test(e.key)) {
        optIdx = e.key.toUpperCase().charCodeAt(0) - 65
      }

      if (optIdx >= 0 && optIdx < currentQuestion.options.length) {
        e.preventDefault()
        const { letter } = parseOption(currentQuestion.options[optIdx], optIdx)
        if (currentQuestion.question_type === 'single_choice') {
          updateDraft(currentQuestion.id, letter)
        } else if (currentQuestion.question_type === 'multiple_choice') {
          const rawVal = getDraftValue(currentQuestion)
          const selectedList = Array.isArray(rawVal) ? rawVal : []
          const next = selectedList.includes(letter)
            ? selectedList.filter((item) => item !== letter)
            : [...selectedList, letter].sort()
          updateDraft(currentQuestion.id, next)
        }
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [
    activeRightTabId,
    currentQuestion,
    getDraftValue,
    handleSubmitAndNext,
    questions.length,
    quizSetId,
    toggleRightFullscreen,
    updateDraft,
  ])

  const progressStats = useMemo(() => {
    const total = questions.length
    if (total === 0) return { correctPct: 0, partialPct: 0, wrongPct: 0 }
    let correct = 0
    let partial = 0
    let wrong = 0
    for (const q of questions) {
      if (q.attempt.grading_status === 'graded') {
        if (q.attempt.verdict === 'correct') correct += 1
        else if (q.attempt.verdict === 'partial') partial += 1
        else wrong += 1
      }
    }
    return {
      correctPct: (correct / total) * 100,
      partialPct: (partial / total) * 100,
      wrongPct: (wrong / total) * 100,
    }
  }, [questions])

  const renderStatusBadge = (q: QuestionDetail) => {
    const { grading_status, verdict } = q.attempt
    if (grading_status === 'queued' || grading_status === 'grading') {
      return <Loader2 className="h-3 w-3 animate-spin text-[var(--status-warn)]" />
    }
    if (grading_status === 'failed') {
      return <AlertCircle className="h-3 w-3 text-[var(--status-error)]" />
    }
    if (grading_status === 'graded') {
      if (verdict === 'correct') {
        return <CheckCircle2 className="h-3 w-3 text-[var(--status-correct)]" />
      }
      if (verdict === 'partial') {
        return <Clock className="h-3 w-3 text-[var(--status-warn)]" />
      }
      return <AlertCircle className="h-3 w-3 text-[var(--status-error)]" />
    }
    return null
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-[var(--bg-canvas)]">
      {/* 紧凑次级工具条 */}
      <div className="flex shrink-0 items-center justify-between gap-2 bg-[var(--bg-canvas)] px-4 py-2">
        <div className="min-w-0 text-xs text-[var(--text-secondary)]">
          {data?.quiz_set.status === 'ready' || data?.quiz_set.status === 'partial_failed' ? (
            <span className="tabular-nums font-medium text-[var(--text-primary)]">
              第 {Math.min(currentIndex + 1, questions.length)} / {questions.length} 题
            </span>
          ) : data?.quiz_set.status === 'failed' ? (
            <span className="text-[var(--status-error)]">出题失败</span>
          ) : data?.quiz_set.total_batches ? (
            <span className="tabular-nums">
              Agent 2 出题中 ({data.quiz_set.completed_batches}/{data.quiz_set.total_batches} 批)...
            </span>
          ) : (
            <span>Agent 2 正在后台出题...</span>
          )}
        </div>

        <div className="relative flex shrink-0 items-center gap-1.5">
          {data?.quiz_set && data.quiz_set.review_rejected_count > 0 && (
            <button
              type="button"
              onClick={() => setReviewLogsOpen((v) => !v)}
              title="查看质检打回与重写日志"
              className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              <span className="tabular-nums">质检拦截 {data.quiz_set.review_rejected_count}</span>
            </button>
          )}
          {data?.quiz_set && (
            <div className="relative">
              <button
                type="button"
                onClick={() => setExportMenuOpen((v) => !v)}
                className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                <Download className="h-3.5 w-3.5" />
                <span>导出 MD</span>
              </button>
              {exportMenuOpen && (
                <div className="absolute right-0 z-20 mt-1.5 w-44 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1.5 text-xs shadow-lg">
                  <a
                    href={`/api/quiz-sets/${data.quiz_set.id}/export?scope=all`}
                    onClick={() => setExportMenuOpen(false)}
                    className="block px-3.5 py-1.5 text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    下载全部题目 (.md)
                  </a>
                  <a
                    href={`/api/quiz-sets/${data.quiz_set.id}/export?scope=wrong`}
                    onClick={() => setExportMenuOpen(false)}
                    className="block px-3.5 py-1.5 text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    下载错题集 (.md)
                  </a>
                  <button
                    type="button"
                    onClick={() => {
                      setExportMenuOpen(false)
                      exportLocal.mutate('all')
                    }}
                    className="block w-full px-3.5 py-1.5 text-left text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    保存全部至本地目录
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setExportMenuOpen(false)
                      exportLocal.mutate('wrong')
                    }}
                    className="block w-full px-3.5 py-1.5 text-left text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                  >
                    保存错题至本地目录
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 3px 三段作答正误分布进度条 */}
      <div className="flex h-[3px] w-full shrink-0 overflow-hidden bg-[var(--bg-elevated)]">
        <div
          style={{ width: `${progressStats.correctPct}%` }}
          className="h-full bg-[var(--status-correct)] transition-[width] duration-300"
        />
        <div
          style={{ width: `${progressStats.partialPct}%` }}
          className="h-full bg-[var(--status-warn)] transition-[width] duration-300"
        />
        <div
          style={{ width: `${progressStats.wrongPct}%` }}
          className="h-full bg-[var(--status-error)] transition-[width] duration-300"
        />
      </div>

      {/* 质检日志按需折叠区 */}
      {reviewLogsOpen && reviewLogsData && (
        <div className="max-h-44 shrink-0 overflow-y-auto border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-4 py-2.5 text-xs">
          <div className="mb-1.5 flex items-center justify-between font-medium text-[var(--text-primary)]">
            <span className="tabular-nums">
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
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-[11px] text-[var(--text-primary)]"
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

      {/* 推荐配比理由条 */}
      {data?.quiz_set.recommendation_note && (
        <div className="mx-4 mb-1 flex items-center gap-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-[11px] text-[var(--text-secondary)]">
          <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent-primary)]" />
          <span className="truncate" title={data.quiz_set.recommendation_note}>
            {data.quiz_set.recommendation_note}
          </span>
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
          <p className="mt-1 text-xs text-[var(--text-muted)]">完成后将自动展示题目</p>
        </div>
      ) : data?.quiz_set.status === 'failed' && questions.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center text-sm text-[var(--status-error)]">
          <AlertCircle className="h-6 w-6" />
          <p>题集生成失败：{data.quiz_set.error_message || '未知错误'}</p>
          <button
            type="button"
            onClick={() => resumeQuiz.mutate(data.quiz_set.id)}
            disabled={resumeQuiz.isPending}
            className="inline-flex items-center gap-1 rounded-full bg-[var(--status-warn)] px-4 py-1.5 text-xs font-medium text-white hover:opacity-90"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            继续生成（断点续传）
          </button>
        </div>
      ) : !currentQuestion ? (
        <div className="flex flex-1 items-center justify-center text-sm text-[var(--text-muted)]">
          暂无题目
        </div>
      ) : (
        <div className="flex flex-1 flex-col overflow-hidden">
          {data?.quiz_set.status === 'partial_failed' && (
            <div className="flex shrink-0 items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--status-warn-soft)] px-4 py-2 text-xs text-[var(--status-warn)]">
              <span>{data.quiz_set.error_message || '部分批次尚未完成'}</span>
              <button
                type="button"
                onClick={() => resumeQuiz.mutate(data.quiz_set.id)}
                disabled={resumeQuiz.isPending}
                className="inline-flex items-center gap-1 rounded-full bg-[var(--status-warn)] px-3 py-1 font-medium text-white hover:opacity-90"
              >
                <RefreshCw className="h-3 w-3" />
                继续生成
              </button>
            </div>
          )}

          {/* 单行横向紧凑游标 + 按需展开题卡总览 */}
          <div className="flex shrink-0 items-start justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-2">
            <div
              className={
                isGridExpanded
                  ? 'flex max-h-40 flex-1 flex-wrap gap-1.5 overflow-y-auto py-0.5'
                  : 'no-scrollbar flex flex-1 flex-nowrap items-center gap-1.5 overflow-x-auto py-0.5'
              }
            >
              {questions.map((q, idx) => {
                const isCurrent = idx === currentIndex
                return (
                  <button
                    key={q.id}
                    ref={(node) => {
                      pillRefs.current[idx] = node
                    }}
                    type="button"
                    onClick={() => setCurrentIndex(idx)}
                    className={`tabular-nums inline-flex h-7 shrink-0 items-center gap-1 rounded-lg border px-2 text-xs transition-colors ${
                      isCurrent
                        ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] font-semibold text-[var(--text-primary)]'
                        : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                    }`}
                  >
                    <span>{idx + 1}</span>
                    {renderStatusBadge(q)}
                  </button>
                )
              })}
            </div>

            {questions.length > 6 && (
              <button
                type="button"
                onClick={() => setIsGridExpanded((v) => !v)}
                title={isGridExpanded ? '收起题号网格' : '展开全部题号'}
                aria-label={isGridExpanded ? '收起题号网格' : '展开全部题号'}
                className="mt-0.5 inline-flex h-7 shrink-0 items-center gap-1 rounded-lg px-2 text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              >
                {isGridExpanded ? (
                  <ChevronUp className="h-3.5 w-3.5" />
                ) : (
                  <LayoutGrid className="h-3.5 w-3.5" />
                )}
              </button>
            )}
          </div>

          {/* 题目正文与交互区 */}
          <div className="flex-1 overflow-y-auto px-5 py-5">
            <div className="mx-auto max-w-[68ch] space-y-4">
              <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5">
                <div className="mb-3 flex items-center justify-between gap-2">
                  <span className="rounded-full bg-[var(--bg-elevated)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]">
                    {QUESTION_TYPE_LABELS[currentQuestion.question_type]}
                  </span>
                  <span className="truncate text-xs text-[var(--text-muted)]">
                    模块：{currentQuestion.module_title}
                  </span>
                </div>

                <div className="font-medium text-[var(--text-primary)]">
                  <MarkdownContent content={currentQuestion.stem} />
                </div>

                {/* 作答区 */}
                <div className="mt-4 space-y-2">
                  {(currentQuestion.question_type === 'single_choice' ||
                    currentQuestion.question_type === 'multiple_choice') &&
                    currentQuestion.options?.map((opt, i) => {
                      const { letter, body } = parseOption(opt, i)
                      const isMulti =
                        currentQuestion.question_type === 'multiple_choice'
                      const rawVal = getDraftValue(currentQuestion)
                      const selectedList = Array.isArray(rawVal) ? rawVal : []
                      const isSelected = isMulti
                        ? selectedList.includes(letter)
                        : rawVal === letter

                      const handleOptionClick = () => {
                        if (!isMulti) {
                          updateDraft(currentQuestion.id, letter)
                        } else {
                          const next = isSelected
                            ? selectedList.filter((item) => item !== letter)
                            : [...selectedList, letter].sort()
                          updateDraft(currentQuestion.id, next)
                        }
                      }

                      return (
                        <button
                          key={`${currentQuestion.id}-${letter}-${i}`}
                          type="button"
                          onClick={handleOptionClick}
                          aria-pressed={isSelected}
                          className={`flex w-full items-start gap-3 rounded-2xl border px-3.5 py-3 text-left text-sm transition-colors ${
                            isSelected
                              ? 'border-[var(--accent-primary)] bg-[var(--accent-primary-soft)] text-[var(--text-primary)]'
                              : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-primary)] hover:border-[var(--border-strong)] hover:bg-[var(--bg-hover)]'
                          }`}
                        >
                          <span
                            className={`mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg font-mono text-xs font-semibold transition-colors ${
                              isSelected
                                ? 'bg-[var(--accent-primary)] text-[var(--accent-primary-fg)]'
                                : 'bg-[var(--bg-elevated)] text-[var(--text-secondary)]'
                            }`}
                          >
                            {letter}
                          </span>
                          <div className="min-w-0 flex-1 pt-0.5">
                            <MarkdownContent content={body} compact />
                          </div>
                          {isMulti && isSelected && (
                            <Check className="mt-1 h-4 w-4 shrink-0 text-[var(--text-primary)]" />
                          )}
                        </button>
                      )
                    })}

                  {currentQuestion.question_type === 'fill_blank' && (
                    <input
                      type="text"
                      value={String(getDraftValue(currentQuestion))}
                      onChange={(e) => updateDraft(currentQuestion.id, e.target.value)}
                      placeholder="请输入填空答案（Ctrl+Enter 提交）..."
                      className="w-full rounded-xl border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-3.5 py-2.5 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
                    />
                  )}

                  {currentQuestion.question_type === 'short_answer' && (
                    <textarea
                      rows={4}
                      value={String(getDraftValue(currentQuestion))}
                      onChange={(e) => updateDraft(currentQuestion.id, e.target.value)}
                      placeholder="请输入你的解答要点（Ctrl+Enter 提交）..."
                      className="w-full rounded-xl border border-[var(--border-strong)] bg-[var(--bg-canvas)] px-3.5 py-2.5 text-sm leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
                    />
                  )}
                </div>
              </div>

              {/* 异步判分结果与解析区 */}
              {currentQuestion.attempt.grading_status !== 'unanswered' && (
                <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-sm text-[var(--text-primary)]">
                  {(currentQuestion.attempt.grading_status === 'queued' ||
                    currentQuestion.attempt.grading_status === 'grading') && (
                    <div className="space-y-2">
                      {currentQuestion.attempt.verdict === 'incorrect' && (
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-[var(--status-error)]">
                            回答错误
                          </span>
                          <span className="tabular-nums rounded-full bg-[var(--status-error-soft)] px-2.5 py-0.5 text-xs font-medium text-[var(--status-error)]">
                            得分：0 分
                          </span>
                        </div>
                      )}
                      <div className="flex items-center gap-2 text-xs text-[var(--status-warn)]">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        <span>
                          {currentQuestion.attempt.verdict === 'incorrect'
                            ? 'Agent 3 正在后台异步生成错因解析，你可以先继续做下一题...'
                            : 'Agent 3 正在后台异步批改中，你可以先继续做下一题...'}
                        </span>
                      </div>
                    </div>
                  )}

                  {currentQuestion.attempt.grading_status === 'failed' && (
                    <div className="flex items-center justify-between gap-2 text-xs text-[var(--status-error)]">
                      <span>
                        批改失败：{currentQuestion.attempt.error_message || '网络异常'}
                      </span>
                      <button
                        type="button"
                        onClick={() => retryGrade.mutate(currentQuestion.id)}
                        disabled={retryGrade.isPending}
                        className="inline-flex shrink-0 items-center gap-1 rounded-full border border-[var(--status-error)]/40 px-3 py-1 text-xs font-medium hover:bg-[var(--status-error-soft)]"
                      >
                        <RefreshCw className="h-3 w-3" />
                        重新批改
                      </button>
                    </div>
                  )}

                  {currentQuestion.attempt.grading_status === 'graded' && (
                    <div className="space-y-3">
                      <div className="flex items-center justify-between">
                        <span
                          className={`text-sm font-semibold ${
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

                      {currentQuestion.attempt.explanation && (
                        <MarkdownContent content={currentQuestion.attempt.explanation} />
                      )}

                      {/* Rubric 已命中 / 遗漏要点双栏对比 */}
                      {(currentQuestion.attempt.hit_points.length > 0 ||
                        currentQuestion.attempt.missed_points.length > 0) && (
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          {currentQuestion.attempt.hit_points.length > 0 && (
                            <div className="rounded-xl bg-[var(--status-correct-soft)] px-3 py-2.5 text-xs text-[var(--status-correct)]">
                              <div className="mb-1 flex items-center gap-1 font-semibold">
                                <CheckCircle2 className="h-3.5 w-3.5" />
                                <span>已命中要点</span>
                              </div>
                              <ul className="space-y-1 pl-4 text-[var(--text-primary)] list-disc">
                                {currentQuestion.attempt.hit_points.map((pt, idx) => (
                                  <li key={idx}>
                                    <MarkdownContent content={pt} compact />
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}
                          {currentQuestion.attempt.missed_points.length > 0 && (
                            <div className="rounded-xl bg-[var(--status-error-soft)] px-3 py-2.5 text-xs text-[var(--status-error)]">
                              <div className="mb-1 flex items-center gap-1 font-semibold">
                                <XCircle className="h-3.5 w-3.5" />
                                <span>遗漏要点</span>
                              </div>
                              <ul className="space-y-1 pl-4 text-[var(--text-primary)] list-disc">
                                {currentQuestion.attempt.missed_points.map((pt, idx) => (
                                  <li key={idx}>
                                    <MarkdownContent content={pt} compact />
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}
                        </div>
                      )}

                      {/* Agent 3 可折叠原文回查引用卡片 */}
                      {currentQuestion.attempt.used_tool_lookup && (
                        <div className="rounded-xl border border-[var(--accent-ref)]/25 bg-[var(--accent-ref-soft)] text-xs text-[var(--accent-ref)]">
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedCitations((prev) => ({
                                ...prev,
                                [currentQuestion.id]: !prev[currentQuestion.id],
                              }))
                            }
                            aria-expanded={Boolean(expandedCitations[currentQuestion.id])}
                            className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left font-medium"
                          >
                            <span className="flex items-center gap-1.5">
                              <BookOpen className="h-3.5 w-3.5 shrink-0" />
                              <span>
                                Agent 3 已回查原始资料核实
                                {currentQuestion.attempt.source_citations.length > 0
                                  ? `（${currentQuestion.attempt.source_citations.length} 处引文）`
                                  : ''}
                              </span>
                            </span>
                            {currentQuestion.attempt.source_citations.length > 0 &&
                              (expandedCitations[currentQuestion.id] ? (
                                <ChevronUp className="h-3.5 w-3.5 shrink-0" />
                              ) : (
                                <ChevronDown className="h-3.5 w-3.5 shrink-0" />
                              ))}
                          </button>

                          {expandedCitations[currentQuestion.id] &&
                            currentQuestion.attempt.source_citations.length > 0 && (
                              <ul className="space-y-1.5 border-t border-[var(--accent-ref)]/15 px-3 py-2.5 text-[11px] leading-relaxed text-[var(--text-primary)]">
                                {currentQuestion.attempt.source_citations.map(
                                  (cit, i) => (
                                    <li key={i}>
                                      <span className="font-medium text-[var(--accent-ref)]">
                                        [{cit.filename}
                                        {cit.heading_path ? ` · ${cit.heading_path}` : ''}]
                                      </span>{' '}
                                      “{cit.excerpt}”
                                    </li>
                                  )
                                )}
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
                              className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-strong)] px-3 py-1 text-xs font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-50"
                            >
                              <Sparkles className="h-3 w-3" />
                              生成详细解析
                            </button>
                          </div>
                        )}

                      <div className="rounded-xl bg-[var(--bg-elevated)] px-3.5 py-2.5 text-xs text-[var(--text-secondary)]">
                        <span className="font-medium text-[var(--text-primary)]">
                          参考答案：
                        </span>
                        <div className="mt-1">
                          <MarkdownContent
                            compact
                            content={
                              Array.isArray(currentQuestion.correct_answer)
                                ? currentQuestion.correct_answer.join('、')
                                : String(currentQuestion.correct_answer)
                            }
                          />
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* 底部胶囊操作栏 */}
          <footer className="flex shrink-0 items-center justify-between gap-2 border-t border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-4 py-3">
            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                disabled={currentIndex === 0}
                onClick={() => setCurrentIndex((i) => Math.max(0, i - 1))}
                className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-1.5 text-xs font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-40"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                <span>上一题</span>
              </button>
              <button
                type="button"
                disabled={currentIndex >= questions.length - 1}
                onClick={() =>
                  setCurrentIndex((i) => Math.min(questions.length - 1, i + 1))
                }
                className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-1.5 text-xs font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-40"
              >
                <span>下一题</span>
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>

            <span className="hidden truncate text-[11px] text-[var(--text-muted)] 2xl:block">
              1-4 选答案 · ←/→ 切题 · Enter 提交 · F 全屏
            </span>

            <button
              type="button"
              onClick={handleSubmitAndNext}
              className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full bg-[var(--accent-primary)] px-4 py-1.5 text-xs font-medium text-[var(--accent-primary-fg)] transition-colors hover:bg-[var(--accent-primary-hover)]"
            >
              <span>
                {currentIndex < questions.length - 1 ? '提交并下一题' : '提交作答'}
              </span>
              <CornerDownLeft className="h-3 w-3 opacity-80" />
            </button>
          </footer>
        </div>
      )}
    </div>
  )
}
