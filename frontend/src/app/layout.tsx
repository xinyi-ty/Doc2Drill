import type { Metadata } from 'next'
import type { ReactNode } from 'react'
import 'katex/dist/katex.min.css'
import './globals.css'
import { Providers } from './providers'

export const metadata: Metadata = {
  title: 'DOC2Drill — 对话式多 Agent 刷题工作台',
  description: '基于私有资料的多 Agent 批量出题与无阻塞异步刷题系统',
}

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="zh-CN" data-theme="light" suppressHydrationWarning>
      <body className="h-screen overflow-hidden antialiased selection:bg-[var(--accent-primary-soft)]">
        <Providers>{children}</Providers>
      </body>
    </html>
  )
}
