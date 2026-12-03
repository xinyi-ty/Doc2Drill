import { create } from 'zustand'
import { persist } from 'zustand/middleware'

interface WorkspaceState {
  activeConversationId: string | null
  activeQuizSetId: string | null
  isDrillFullscreen: boolean
  isModulesExpanded: boolean
  setActiveConversationId: (id: string | null) => void
  openQuizSet: (quizSetId: string) => void
  closeDrillPanel: () => void
  toggleDrillFullscreen: () => void
  toggleModulesExpanded: () => void
}

export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set) => ({
      activeConversationId: null,
      activeQuizSetId: null,
      isDrillFullscreen: false,
      isModulesExpanded: true,
      setActiveConversationId: (id) =>
        set({
          activeConversationId: id,
          activeQuizSetId: null,
          isDrillFullscreen: false,
        }),
      openQuizSet: (quizSetId) =>
        set({ activeQuizSetId: quizSetId }),
      closeDrillPanel: () =>
        set({ activeQuizSetId: null, isDrillFullscreen: false }),
      toggleDrillFullscreen: () =>
        set((state) => ({ isDrillFullscreen: !state.isDrillFullscreen })),
      toggleModulesExpanded: () =>
        set((state) => ({ isModulesExpanded: !state.isModulesExpanded })),
    }),
    {
      name: 'doc2drill-workspace-storage',
    }
  )
)
