'use client'

import { Check, Copy } from 'lucide-react'
import { isValidElement, type ReactNode, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'

interface MarkdownContentProps {
  content: string
  className?: string
  compact?: boolean
}

function extractNodeText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractNodeText).join('')
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractNodeText(node.props.children)
  }
  return ''
}

function CodeBlock({ code, language }: { code: string; language: string }) {
  const [copied, setCopied] = useState(false)

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // Ignore clipboard failure in restricted contexts.
    }
  }

  return (
    <div className="my-3 overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]">
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-3.5 py-1.5 text-[11px] text-[var(--text-muted)]">
        <span className="font-mono lowercase">{language}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
        >
          {copied ? (
            <>
              <Check className="h-3 w-3" />
              <span>已复制</span>
            </>
          ) : (
            <>
              <Copy className="h-3 w-3" />
              <span>复制</span>
            </>
          )}
        </button>
      </div>
      <pre className="overflow-x-auto px-4 py-3 font-mono text-[12.5px] leading-relaxed text-[var(--text-primary)]">
        <code>{code}</code>
      </pre>
    </div>
  )
}

export function MarkdownContent({
  content,
  className = '',
  compact = false,
}: MarkdownContentProps) {
  return (
    <div
      className={`md-body ${compact ? 'md-body-compact' : ''} ${className}`.trim()}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={{
          pre({ children }) {
            const codeEl = isValidElement<{
              className?: string
              children?: ReactNode
            }>(children)
              ? children
              : null
            if (!codeEl) {
              return (
                <pre className="my-3 overflow-x-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5 font-mono text-[12.5px]">
                  {children}
                </pre>
              )
            }
            const raw = extractNodeText(codeEl.props.children).replace(/\n$/, '')
            const match = /language-([\w-]+)/.exec(codeEl.props.className ?? '')
            return <CodeBlock code={raw} language={match?.[1] ?? 'text'} />
          },
          code({ className: codeClass, children, ...props }) {
            return (
              <code
                className={`rounded-md bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[0.85em] text-[var(--text-primary)] ${codeClass ?? ''}`}
                {...props}
              >
                {children}
              </code>
            )
          },
          table({ children }) {
            return (
              <div className="my-3 overflow-x-auto rounded-xl border border-[var(--border-subtle)]">
                <table className="w-full border-collapse text-left text-xs">
                  {children}
                </table>
              </div>
            )
          },
          thead({ children }) {
            return (
              <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)]">
                {children}
              </thead>
            )
          },
          th({ children }) {
            return <th className="px-3 py-2 font-semibold">{children}</th>
          },
          td({ children }) {
            return (
              <td className="border-t border-[var(--border-subtle)] px-3 py-2">
                {children}
              </td>
            )
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  )
}
