'use client'

import { RefreshCw, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { useWorkspaceStore } from '@/features/workspace'
import { useSettings } from '../hooks/use-settings'

interface SettingsDialogProps {
  open: boolean
  onClose: () => void
}

export function SettingsDialog({ open, onClose }: SettingsDialogProps) {
  const { data: settings, refetch, isFetching } = useSettings()
  const { consolidationMaxQuestions, setConsolidationMaxQuestions } =
    useWorkspaceStore()
  const [limitDraft, setLimitDraft] = useState(
    String(consolidationMaxQuestions)
  )

  useEffect(() => {
    if (open) {
      setLimitDraft(String(consolidationMaxQuestions))
    }
  }, [open, consolidationMaxQuestions])

  const commitConsolidationLimit = useCallback(
    (rawValue: string) => {
      const parsed = Number.parseInt(rawValue, 10)
      if (Number.isNaN(parsed)) {
        setLimitDraft(String(consolidationMaxQuestions))
        return
      }
      const clamped = Math.min(100, Math.max(10, parsed))
      setConsolidationMaxQuestions(clamped)
      setLimitDraft(String(clamped))
    },
    [consolidationMaxQuestions, setConsolidationMaxQuestions]
  )

  const handleClose = useCallback(() => {
    commitConsolidationLimit(limitDraft)
    onClose()
  }, [commitConsolidationLimit, limitDraft, onClose])

  useEffect(() => {
    if (!open) return
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') handleClose()
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [open, handleClose])

  if (!open) return null

  const rows = [
    { label: 'Base URL', value: settings?.base_url || '未配置' },
    {
      label: 'API Key',
      value: settings?.has_api_key ? settings.api_key_preview : '未配置',
    },
    { label: '默认模型', value: settings?.default_model || '未配置' },
    {
      label: '分角色模型路由',
      value: `A1: ${settings?.agent1_model || '默认'} · A2: ${
        settings?.agent2_model || '默认'
      } · A3: ${settings?.agent3_model || '默认'}`,
    },
    {
      label: '单对话资料上限',
      value: `${(settings?.max_conversation_chars ?? 250000).toLocaleString()} 字`,
    },
  ]

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
      onClick={handleClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-dialog-title"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-md rounded-3xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-xl"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2
              id="settings-dialog-title"
              className="text-base font-semibold text-[var(--text-primary)]"
            >
              系统与模型配置
            </h2>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              由根目录 .env 与 config.yaml 管理，修改后点刷新生效
            </p>
          </div>
          <button
            type="button"
            onClick={handleClose}
            aria-label="关闭"
            className="rounded-full p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-5 divide-y divide-[var(--border-subtle)] text-xs">
          {rows.map((row) => (
            <div
              key={row.label}
              className="flex items-center justify-between gap-4 py-2.5"
            >
              <span className="shrink-0 text-[var(--text-secondary)]">
                {row.label}
              </span>
              <span className="tabular-nums truncate font-mono text-[var(--text-primary)]">
                {row.value}
              </span>
            </div>
          ))}
          <div className="flex items-center justify-between gap-4 py-2.5">
            <div>
              <div className="text-[var(--text-secondary)]">一键巩固题目上限</div>
              <div className="mt-0.5 text-[10px] text-[var(--text-muted)]">
                范围 10–100 题，允许模型少于上限且优先以对话要求为准
              </div>
            </div>
            <div className="flex items-center gap-1.5">
              <input
                type="text"
                inputMode="numeric"
                value={limitDraft}
                onChange={(e) => setLimitDraft(e.target.value.replace(/\D/g, ''))}
                onBlur={() => commitConsolidationLimit(limitDraft)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    commitConsolidationLimit(limitDraft)
                    e.currentTarget.blur()
                  }
                }}
                aria-label="一键巩固题目上限"
                className="w-16 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-1 text-right font-mono text-xs text-[var(--text-primary)] tabular-nums focus:border-[var(--border-strong)] focus:outline-none"
              />
              <span className="text-[var(--text-muted)]">题</span>
            </div>
          </div>
        </div>

        <div className="mt-6 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => refetch()}
            disabled={isFetching}
            className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] px-4 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? 'animate-spin' : ''}`} />
            刷新状态
          </button>
          <button
            type="button"
            onClick={handleClose}
            className="rounded-full bg-[var(--accent-primary)] px-4 py-1.5 text-xs font-medium text-[var(--accent-primary-fg)] transition-colors hover:bg-[var(--accent-primary-hover)]"
          >
            关闭
          </button>
        </div>
      </div>
    </div>
  )
}
