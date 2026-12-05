'use client'

import { useId } from 'react'

interface QuizFlowLogoProps {
  className?: string
}

export function QuizFlowLogo({ className = 'h-5 w-5' }: QuizFlowLogoProps) {
  const rawId = useId()
  const mainGradId = `qf-main-${rawId}`
  const lobeGradId = `qf-lobe-${rawId}`

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      <defs>
        <linearGradient
          id={mainGradId}
          x1="4"
          y1="6"
          x2="28"
          y2="26"
          gradientUnits="userSpaceOnUse"
        >
          <stop offset="0%" stopColor="#3B82F6" />
          <stop offset="50%" stopColor="#6366F1" />
          <stop offset="100%" stopColor="#06B6D4" />
        </linearGradient>
        <linearGradient
          id={lobeGradId}
          x1="8"
          y1="3"
          x2="24"
          y2="29"
          gradientUnits="userSpaceOnUse"
        >
          <stop offset="0%" stopColor="#60A5FA" stopOpacity="0.85" />
          <stop offset="50%" stopColor="#818CF8" stopOpacity="0.85" />
          <stop offset="100%" stopColor="#22D3EE" stopOpacity="0.85" />
        </linearGradient>
      </defs>

      <path
        d="M16 12.2C14.2 8.2 10.6 6.2 9.4 7.8C8.2 9.4 10.8 12.5 14.5 14.3M16 12.2C17.8 8.2 21.4 6.2 22.6 7.8C23.8 9.4 21.2 12.5 17.5 14.3"
        stroke={`url(#${lobeGradId})`}
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <path
        d="M16 19.8C14.2 23.8 10.6 25.8 9.4 24.2C8.2 22.6 10.8 19.5 14.5 17.7M16 19.8C17.8 23.8 21.4 25.8 22.6 24.2C23.8 22.6 21.2 19.5 17.5 17.7"
        stroke={`url(#${lobeGradId})`}
        strokeWidth="1.5"
        strokeLinecap="round"
      />

      <path
        d="M16 16C13.6 12.2 10.5 10.5 7.8 10.5C4.9 10.5 3.2 12.9 3.2 16C3.2 19.1 4.9 21.5 7.8 21.5C10.5 21.5 13.6 19.8 16 16ZM16 16C18.4 12.2 21.5 10.5 24.2 10.5C27.1 10.5 28.8 12.9 28.8 16C28.8 19.1 27.1 21.5 24.2 21.5C21.5 21.5 18.4 19.8 16 16Z"
        stroke={`url(#${mainGradId})`}
        strokeWidth="2.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />

      <circle cx="8.2" cy="16" r="1.25" fill="#6366F1" />
      <circle cx="23.8" cy="16" r="1.25" fill="#06B6D4" />
      <circle cx="16" cy="4.8" r="1.1" fill="#3B82F6" />
      <circle cx="16" cy="27.2" r="1.1" fill="#22D3EE" />
    </svg>
  )
}
