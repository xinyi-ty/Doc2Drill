'use client'

import { AlertCircle, ChevronDown, ChevronRight, Loader2 } from 'lucide-react'
import { useState } from 'react'
import type { ToolTraceStep } from '@/lib/types/api'

interface ToolTraceTimelineProps {
  steps: ToolTraceStep[]
  statusLabel?: string | null
  isLive?: boolean
}

export function ToolTraceTimeline({
  steps,
  statusLabel = null,
  isLive = false,
}: ToolTraceTimelineProps) {
  const [expanded, setExpanded] = useState(false)

  if (steps.length === 0 && !statusLabel) {
    return null
  }

  if (!isLive && steps.length > 0 && !expanded) {
    const labelSummary = Array.from(new Set(steps.map((s) => s.label)))
      .slice(0, 3)
      .join('、')
    const hasError = steps.some((s) => s.ok === false || s.status === 'error')
    return (
      <div className="mb-2">
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="inline-flex max-w-full items-center gap-1 py-0.5 text-xs text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)]"
        >
          {hasError && (
            <AlertCircle className="h-3 w-3 shrink-0 text-[var(--status-error)]" />
          )}
          <span className="truncate">
            已调用 {steps.length} 个工具 · {labelSummary}
          </span>
          <ChevronRight className="h-3 w-3 shrink-0 opacity-70" />
        </button>
      </div>
    )
  }

  const hasRunningStep = steps.some((s) => s.status === 'running')

  return (
    <div className="mb-2.5 text-xs">
      {!isLive && steps.length > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(false)}
          className="mb-1.5 inline-flex items-center gap-1 py-0.5 text-xs text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)]"
        >
          <span>已调用 {steps.length} 个工具</span>
          <ChevronDown className="h-3 w-3 opacity-70" />
        </button>
      )}

      <div className="ml-1 space-y-1 border-l border-[var(--border-subtle)] pl-3">
        {steps.map((step) => {
          const isRunning = step.status === 'running'
          const isFailed = step.status === 'error' || step.ok === false
          const desc = isRunning
            ? step.detail
            : step.summary || step.detail || ''

          return (
            <div
              key={step.id}
              className="flex items-start justify-between gap-3 leading-relaxed"
            >
              <div className="flex min-w-0 items-start gap-2">
                {isRunning ? (
                  <Loader2 className="mt-1 h-3 w-3 shrink-0 animate-spin text-[var(--text-muted)]" />
                ) : isFailed ? (
                  <AlertCircle className="mt-1 h-3 w-3 shrink-0 text-[var(--status-error)]" />
                ) : (
                  <span
                    aria-hidden="true"
                    className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--text-muted)]/60"
                  />
                )}
                <div className="min-w-0">
                  <span
                    className={
                      isRunning
                        ? 'text-[var(--text-primary)]'
                        : 'text-[var(--text-secondary)]'
                    }
                  >
                    {step.label}
                  </span>
                  {desc && (
                    <span className="ml-1.5 break-all text-[var(--text-muted)]">
                      {desc}
                    </span>
                  )}
                </div>
              </div>
              {typeof step.latency_ms === 'number' && !isRunning && (
                <span className="tabular-nums shrink-0 text-[11px] text-[var(--text-muted)]/65">
                  {step.latency_ms}ms
                </span>
              )}
            </div>
          )
        })}

        {isLive && statusLabel && !hasRunningStep && (
          <div className="flex items-center gap-2 text-[var(--text-muted)]">
            <Loader2 className="h-3 w-3 shrink-0 animate-spin" />
            <span>{statusLabel}</span>
          </div>
        )}
      </div>
    </div>
  )
}
