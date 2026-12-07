'use client'

interface QuizSetBadgeIconProps {
  className?: string
}

export function QuizSetBadgeIcon({ className = 'h-9 w-9' }: QuizSetBadgeIconProps) {
  return (
    <div
      aria-hidden="true"
      className={`inline-flex items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-transparent text-[var(--text-primary)] ${className}`}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.9"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="h-5 w-5"
      >
        <path d="M19 17V5a2 2 0 0 0-2-2H4" />
        <path d="M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3" />
        <path d="M10 8h5" />
        <path d="M10 12h5" />
      </svg>
    </div>
  )
}
