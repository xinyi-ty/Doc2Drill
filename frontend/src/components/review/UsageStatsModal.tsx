'use client'

import { BarChart3, Loader2, X } from 'lucide-react'
import { useEffect } from 'react'
import { useConversationUsage } from '@/lib/hooks/use-workspace'

interface UsageStatsModalProps {
  open: boolean
  conversationId: string | null
  onClose: () => void
}

export function UsageStatsModal({
  open,
  conversationId,
  onClose,
}: UsageStatsModalProps) {
  const { data: usageData, isLoading } = useConversationUsage(
    open ? conversationId : null
  )

  useEffect(() => {
    if (!open) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [open, onClose])

  if (!open || !conversationId) return null

  const cacheHitPct = Math.min(
    100,
    Math.max(0, Math.round((usageData?.cache_hit_rate ?? 0) * 1000) / 10)
  )
  const totalEstimatedCost = usageData?.estimated_cost ?? 0
  const maxRoleCost = Math.max(
    ...(usageData?.by_role.map((r) => r.estimated_cost) ?? [0]),
    0
  )

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="成本与缓存统计"
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[85vh] w-full max-w-2xl flex-col overflow-hidden rounded-3xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-xl"
      >
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-6 py-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
            <BarChart3 className="h-4 w-4 text-[var(--text-secondary)]" />
            <span>成本与缓存统计</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭成本统计"
            className="rounded-full p-1.5 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-5">
          {isLoading ? (
            <div className="flex items-center justify-center py-12 text-sm text-[var(--text-secondary)]">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              正在统计 Token 与费用...
            </div>
          ) : (
            <div className="space-y-6">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5">
                  <div className="text-[11px] text-[var(--text-muted)]">总调用次数</div>
                  <div className="tabular-nums mt-1 text-lg font-semibold text-[var(--text-primary)]">
                    {usageData?.total_calls ?? 0}
                  </div>
                </div>
                <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5">
                  <div className="text-[11px] text-[var(--text-muted)]">
                    输入 / 缓存命中
                  </div>
                  <div className="tabular-nums mt-1 text-sm font-semibold text-[var(--text-primary)]">
                    {(usageData?.input_tokens ?? 0).toLocaleString()} /{' '}
                    <span className="text-[var(--status-correct)]">
                      {(usageData?.cached_tokens ?? 0).toLocaleString()}
                    </span>
                  </div>
                </div>
                <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5">
                  <div className="text-[11px] text-[var(--text-muted)]">缓存命中率</div>
                  <div className="tabular-nums mt-1 text-lg font-semibold text-[var(--status-correct)]">
                    {cacheHitPct.toFixed(1)}%
                  </div>
                  <div className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                    <div
                      style={{ width: `${cacheHitPct}%` }}
                      className="h-full rounded-full bg-[var(--status-correct)] transition-[width]"
                    />
                  </div>
                </div>
                <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5">
                  <div className="text-[11px] text-[var(--text-muted)]">估算费用</div>
                  <div className="tabular-nums mt-1 text-lg font-semibold text-[var(--text-primary)]">
                    {totalEstimatedCost.toFixed(4)}
                  </div>
                </div>
              </div>

              <div>
                <h3 className="mb-2.5 text-xs font-semibold text-[var(--text-secondary)]">
                  分 Agent 角色消耗明细
                </h3>
                {!usageData?.by_role.length ? (
                  <p className="text-xs text-[var(--text-muted)]">暂无调用记录</p>
                ) : (
                  <div className="overflow-x-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead>
                        <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)]">
                          <th className="px-3.5 py-2.5 font-medium">角色</th>
                          <th className="px-3 py-2.5 font-medium">次数</th>
                          <th className="px-3 py-2.5 font-medium">Input</th>
                          <th className="px-3 py-2.5 font-medium">Cached</th>
                          <th className="px-3 py-2.5 font-medium">Output</th>
                          <th className="px-3.5 py-2.5 font-medium">费用与占比</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--border-subtle)]">
                        {usageData.by_role.map((row) => {
                          const sharePct =
                            maxRoleCost > 0
                              ? Math.round((row.estimated_cost / maxRoleCost) * 100)
                              : 0
                          return (
                            <tr key={row.agent_role}>
                              <td className="px-3.5 py-2.5 font-mono font-medium text-[var(--text-primary)]">
                                {row.agent_role}
                              </td>
                              <td className="tabular-nums px-3 py-2.5 text-[var(--text-secondary)]">
                                {row.calls}
                              </td>
                              <td className="tabular-nums px-3 py-2.5 text-[var(--text-secondary)]">
                                {row.input_tokens.toLocaleString()}
                              </td>
                              <td className="tabular-nums px-3 py-2.5 text-[var(--status-correct)]">
                                {row.cached_tokens.toLocaleString()}
                              </td>
                              <td className="tabular-nums px-3 py-2.5 text-[var(--text-secondary)]">
                                {row.output_tokens.toLocaleString()}
                              </td>
                              <td className="px-3.5 py-2.5">
                                <div className="flex items-center gap-2">
                                  <span className="tabular-nums font-mono text-[var(--text-primary)]">
                                    {row.estimated_cost.toFixed(4)}
                                  </span>
                                  <div className="h-1.5 w-16 overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                                    <div
                                      style={{ width: `${sharePct}%` }}
                                      className="h-full rounded-full bg-[var(--accent-primary)]"
                                    />
                                  </div>
                                </div>
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
