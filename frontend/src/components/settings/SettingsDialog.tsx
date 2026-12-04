'use client'

import { RefreshCw, X } from 'lucide-react'
import { useSettings } from '@/lib/hooks/use-workspace'

interface SettingsDialogProps {
  open: boolean
  onClose: () => void
}

export function SettingsDialog({ open, onClose }: SettingsDialogProps) {
  const { data: settings, refetch, isFetching } = useSettings()

  if (!open) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 backdrop-blur-xs">
      <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-6 shadow-xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-slate-900">系统与模型配置状态</h2>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="space-y-3 text-sm">
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
            模型与密钥由根目录 <code className="font-mono text-slate-900">.env</code>{' '}
            管理，项目运行参数由{' '}
            <code className="font-mono text-slate-900">config.yaml</code> 统一管理。修改{' '}
            <code className="font-mono text-slate-900">.env</code> 后点击下方刷新即可生效。
          </div>

          <div className="space-y-2 rounded-lg border border-slate-200 p-3 text-xs">
            <div className="flex justify-between gap-2">
              <span className="text-slate-500">Base URL</span>
              <span className="truncate font-mono text-slate-900">
                {settings?.base_url || '未配置'}
              </span>
            </div>
            <div className="flex justify-between gap-2">
              <span className="text-slate-500">API Key</span>
              <span
                className={`font-mono ${
                  settings?.has_api_key ? 'text-emerald-700' : 'text-rose-600'
                }`}
              >
                {settings?.has_api_key ? settings.api_key_preview : '未配置'}
              </span>
            </div>
            <div className="flex justify-between gap-2">
              <span className="text-slate-500">默认模型</span>
              <span className="font-mono text-slate-900">
                {settings?.default_model || '未配置'}
              </span>
            </div>
            <div className="flex justify-between gap-2">
              <span className="text-slate-500">分角色模型路由</span>
              <span className="font-mono text-[11px] text-slate-700">
                A1: {settings?.agent1_model || '默认'} · A2:{' '}
                {settings?.agent2_model || '默认'} · A3:{' '}
                {settings?.agent3_model || '默认'}
              </span>
            </div>
            <div className="flex justify-between gap-2">
              <span className="text-slate-500">单对话资料上限</span>
              <span className="font-mono text-slate-900">
                {settings?.max_conversation_chars ?? 10000} 字
              </span>
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => refetch()}
              disabled={isFetching}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? 'animate-spin' : ''}`} />
              刷新配置状态
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg bg-teal-600 px-4 py-2 text-xs font-medium text-white hover:bg-teal-700"
            >
              关闭
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
