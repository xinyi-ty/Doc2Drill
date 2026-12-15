'use client'

import { useEffect, useRef, useState } from 'react'
import { ChatWorkspace } from '@/features/chat'
import { SettingsDialog } from '@/features/settings'
import {
  ConversationSidebar,
  MAX_RIGHT_WIDTH,
  RightWorkspacePanel,
  useConversations,
  useWorkspaceStore,
} from '@/features/workspace'

const FULLSCREEN_SNAP_THRESHOLD = MAX_RIGHT_WIDTH + 9

export default function HomePage() {
  const { data: conversations = [] } = useConversations()
  const {
    activeConversationId,
    isDraftNewConversation,
    rightTabs,
    activeRightTabId,
    isRightFullscreen,
    theme,
    setActiveConversationId,
    openQuizSet,
    setRightPanelWidth,
    setRightFullscreen,
    toggleSidebarCollapsed,
  } = useWorkspaceStore()

  const [settingsOpen, setSettingsOpen] = useState(false)
  const [isResizing, setIsResizing] = useState(false)
  const workspaceRef = useRef<HTMLDivElement>(null)
  const appliedDeepLinkRef = useRef(false)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])

  useEffect(() => {
    if (appliedDeepLinkRef.current) return
    const params = new URLSearchParams(window.location.search)
    const urlConvId = params.get('conversationId')
    const urlQuizSetId = params.get('quizSetId')
    if (urlConvId || urlQuizSetId) {
      appliedDeepLinkRef.current = true
      if (urlConvId) {
        setActiveConversationId(urlConvId)
      }
      if (urlQuizSetId) {
        openQuizSet(urlQuizSetId)
      }
      return
    }
    if (!activeConversationId && !isDraftNewConversation && conversations.length > 0) {
      setActiveConversationId(conversations[0].id)
    }
  }, [
    activeConversationId,
    isDraftNewConversation,
    conversations,
    openQuizSet,
    setActiveConversationId,
  ])

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const isEditingText =
        target?.tagName === 'INPUT' ||
        target?.tagName === 'TEXTAREA' ||
        target?.tagName === 'SELECT' ||
        Boolean(target?.isContentEditable)
      if (!isEditingText && !e.ctrlKey && !e.metaKey && !e.altKey && e.key === '[') {
        e.preventDefault()
        toggleSidebarCollapsed()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [toggleSidebarCollapsed])

  useEffect(() => {
    if (!isResizing) return
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'

    const handleMouseMove = (e: MouseEvent) => {
      const container = workspaceRef.current
      if (!container) return
      const rect = container.getBoundingClientRect()
      if (rect.width <= 0) return
      const rightWidthPct = ((rect.right - e.clientX) / rect.width) * 100
      if (rightWidthPct >= FULLSCREEN_SNAP_THRESHOLD) {
        setRightPanelWidth(MAX_RIGHT_WIDTH)
        setRightFullscreen(true)
        setIsResizing(false)
        return
      }
      setRightPanelWidth(rightWidthPct)
    }

    const handleMouseUp = () => {
      setIsResizing(false)
    }

    window.addEventListener('mousemove', handleMouseMove)
    window.addEventListener('mouseup', handleMouseUp)
    return () => {
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      window.removeEventListener('mousemove', handleMouseMove)
      window.removeEventListener('mouseup', handleMouseUp)
    }
  }, [isResizing, setRightFullscreen, setRightPanelWidth])

  const hasRightPanel = rightTabs.length > 0 && activeRightTabId !== null
  const showChatPane = !(hasRightPanel && isRightFullscreen)
  const showSplitResizer = hasRightPanel && !isRightFullscreen

  return (
    <main className="flex h-screen w-screen overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      <ConversationSidebar onOpenSettings={() => setSettingsOpen(true)} />

      <div ref={workspaceRef} className="flex min-w-0 flex-1 overflow-hidden">
        {showChatPane && <ChatWorkspace conversationId={activeConversationId} />}

        {showSplitResizer && (
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="拖拽调整右侧面板宽度"
            onMouseDown={(e) => {
              e.preventDefault()
              setIsResizing(true)
            }}
            className="group relative z-10 w-px shrink-0 cursor-col-resize select-none"
          >
            <div className="absolute inset-y-0 -left-1 -right-1" />
            <div
              className={`h-full w-full transition-colors ${
                isResizing
                  ? 'bg-[var(--text-muted)]'
                  : 'bg-[var(--border-subtle)] group-hover:bg-[var(--text-muted)]'
              }`}
            />
          </div>
        )}

        {hasRightPanel && <RightWorkspacePanel />}
      </div>

      <SettingsDialog
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
      />
    </main>
  )
}
