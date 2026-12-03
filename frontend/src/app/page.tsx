'use client'

import { useEffect, useState } from 'react'
import { ChatWorkspace } from '@/components/chat/ChatWorkspace'
import { DrillPanel } from '@/components/drill/DrillPanel'
import { SettingsDialog } from '@/components/settings/SettingsDialog'
import { ConversationSidebar } from '@/components/sidebar/ConversationSidebar'
import { useConversations, useCreateConversation } from '@/lib/hooks/use-workspace'
import { useWorkspaceStore } from '@/lib/stores/workspace-store'

export default function HomePage() {
  const { data: conversations = [] } = useConversations()
  const createConv = useCreateConversation()
  const {
    activeConversationId,
    activeQuizSetId,
    isDrillFullscreen,
    setActiveConversationId,
  } = useWorkspaceStore()

  const [settingsOpen, setSettingsOpen] = useState(false)

  useEffect(() => {
    if (!activeConversationId && conversations.length > 0) {
      setActiveConversationId(conversations[0].id)
    }
  }, [activeConversationId, conversations, setActiveConversationId])

  const handleCreateConversation = () => {
    createConv.mutate(undefined, {
      onSuccess: (conv) => setActiveConversationId(conv.id),
    })
  }

  return (
    <main className="flex h-screen w-screen overflow-hidden bg-slate-100">
      <ConversationSidebar onOpenSettings={() => setSettingsOpen(true)} />

      {!(activeQuizSetId && isDrillFullscreen) && (
        <ChatWorkspace
          conversationId={activeConversationId}
          onCreateConversation={handleCreateConversation}
        />
      )}

      {activeQuizSetId && <DrillPanel />}

      <SettingsDialog
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
      />
    </main>
  )
}
