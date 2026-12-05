'use client'

import { useId } from 'react'

interface QuizSetBadgeIconProps {
  className?: string
}

export function QuizSetBadgeIcon({ className = 'h-9 w-9' }: QuizSetBadgeIconProps) {
  const rawId = useId()
  const ribbonAId = `qs-ra-${rawId}`
  const ribbonBId = `qs-rb-${rawId}`
  const starId = `qs-star-${rawId}`

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      <defs>
        <linearGradient id={ribbonAId} x1="7" y1="10" x2="33" y2="30" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#38BDF8" />
          <stop offset="55%" stopColor="#3B82F6" />
          <stop offset="100%" stopColor="#4F46E5" />
        </linearGradient>
        <linearGradient id={ribbonBId} x1="33" y1="10" x2="7" y2="30" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#60A5FA" />
          <stop offset="55%" stopColor="#6366F1" />
          <stop offset="100%" stopColor="#2563EB" />
        </linearGradient>
        <linearGradient id={starId} x1="16" y1="16" x2="24" y2="24" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#3B82F6" />
          <stop offset="100%" stopColor="#6366F1" />
        </linearGradient>
      </defs>

      {/* 随主题自适应的柔和中性微底，消除深黑块割裂感 */}
      <rect
        x="1"
        y="1"
        width="38"
        height="38"
        rx="11"
        fill="var(--bg-elevated)"
        stroke="var(--border-subtle)"
      />

      {/* 对称交织双结丝带 */}
      <path
        d="M12.5 26.2C8.6 26.2 6.8 23.1 6.8 20C6.8 16.9 8.8 13.8 12.6 13.8C15.5 13.8 17.5 16.5 20 20C22.5 23.5 24.5 26.2 27.4 26.2C31.2 26.2 33.2 23.1 33.2 20C33.2 16.9 31.4 13.8 27.5 13.8"
        stroke={`url(#${ribbonAId})`}
        strokeWidth="2.15"
        strokeLinecap="round"
      />
      <path
        d="M27.5 13.8C24.5 13.8 22.5 16.5 20 20C17.5 23.5 15.5 26.2 12.5 26.2"
        stroke={`url(#${ribbonBId})`}
        strokeWidth="2.15"
        strokeLinecap="round"
      />
      <path
        d="M13.5 11.4C15.8 9.2 18.6 10.2 20 13.4C21.4 10.2 24.2 9.2 26.5 11.4M13.5 28.6C15.8 30.8 18.6 29.8 20 26.6C21.4 29.8 24.2 30.8 26.5 28.6"
        stroke={`url(#${ribbonAId})`}
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeOpacity="0.78"
      />

      {/* 中心蓝靛星芒 */}
      <path
        d="M20 15.8L21.15 18.85L24.2 20L21.15 21.15L20 24.2L18.85 21.15L15.8 20L18.85 18.85L20 15.8Z"
        fill={`url(#${starId})`}
      />
    </svg>
  )
}
