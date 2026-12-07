import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export type ThemeMode = 'light' | 'dark'

export type RightTab =
  | { id: 'materials'; type: 'materials'; title: string }
  | { id: string; type: 'document'; docId: string; title: string }
  | { id: string; type: 'quiz'; quizSetId: string; title: string }

export const MIN_RIGHT_WIDTH = 34
export const MAX_RIGHT_WIDTH = 64

export interface PendingJumpTarget {
  quizSetId: string
  questionId: string
}

interface WorkspaceState {
  activeConversationId: string | null
  isDraftNewConversation: boolean
  rightTabs: RightTab[]
  activeRightTabId: string | null
  isRightFullscreen: boolean
  isSidebarCollapsed: boolean
  rightPanelWidth: number
  theme: ThemeMode
  weaknessAdaptiveEnabled: boolean
  consolidationMaxQuestions: number
  pendingJumpTarget: PendingJumpTarget | null
  startNewConversation: () => void
  setActiveConversationId: (id: string | null) => void
  openMaterialsTab: () => void
  openDocumentTab: (docId: string, title: string) => void
  openQuizSet: (quizSetId: string, title?: string, targetQuestionId?: string) => void
  clearPendingJumpTarget: () => void
  setActiveRightTab: (tabId: string) => void
  closeRightTab: (tabId: string) => void
  closeRightPanel: () => void
  toggleRightFullscreen: () => void
  setRightFullscreen: (fullscreen: boolean) => void
  toggleSidebarCollapsed: () => void
  setRightPanelWidth: (width: number) => void
  toggleTheme: () => void
  setWeaknessAdaptiveEnabled: (enabled: boolean) => void
  toggleWeaknessAdaptive: () => void
  setConsolidationMaxQuestions: (limit: number) => void
}

function upsertRightTab(tabs: RightTab[], nextTab: RightTab): RightTab[] {
  const existingIdx = tabs.findIndex((t) => t.id === nextTab.id)
  if (existingIdx === -1) return [...tabs, nextTab]
  if (tabs[existingIdx].title === nextTab.title) return tabs
  return tabs.map((t, i) => (i === existingIdx ? nextTab : t))
}

export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set) => ({
      activeConversationId: null,
      isDraftNewConversation: false,
      rightTabs: [],
      activeRightTabId: null,
      isRightFullscreen: false,
      isSidebarCollapsed: false,
      rightPanelWidth: 46,
      theme: 'light',
      weaknessAdaptiveEnabled: true,
      consolidationMaxQuestions: 15,
      pendingJumpTarget: null,
      startNewConversation: () =>
        set({
          activeConversationId: null,
          isDraftNewConversation: true,
          rightTabs: [],
          activeRightTabId: null,
          isRightFullscreen: false,
          pendingJumpTarget: null,
        }),
      setActiveConversationId: (id) =>
        set({
          activeConversationId: id,
          isDraftNewConversation: id === null,
          rightTabs: [],
          activeRightTabId: null,
          isRightFullscreen: false,
          pendingJumpTarget: null,
        }),
      openMaterialsTab: () =>
        set((state) => {
          const tab: RightTab = {
            id: 'materials',
            type: 'materials',
            title: '资料与模块',
          }
          return {
            rightTabs: upsertRightTab(state.rightTabs, tab),
            activeRightTabId: tab.id,
          }
        }),
      openDocumentTab: (docId, title) =>
        set((state) => {
          const tab: RightTab = {
            id: `doc:${docId}`,
            type: 'document',
            docId,
            title,
          }
          return {
            rightTabs: upsertRightTab(state.rightTabs, tab),
            activeRightTabId: tab.id,
          }
        }),
      openQuizSet: (quizSetId, title = '练习题集', targetQuestionId) =>
        set((state) => {
          const tab: RightTab = {
            id: `quiz:${quizSetId}`,
            type: 'quiz',
            quizSetId,
            title,
          }
          return {
            rightTabs: upsertRightTab(state.rightTabs, tab),
            activeRightTabId: tab.id,
            pendingJumpTarget: targetQuestionId
              ? { quizSetId, questionId: targetQuestionId }
              : state.pendingJumpTarget,
          }
        }),
      clearPendingJumpTarget: () => set({ pendingJumpTarget: null }),
      setActiveRightTab: (tabId) => set({ activeRightTabId: tabId }),
      closeRightTab: (tabId) =>
        set((state) => {
          const nextTabs = state.rightTabs.filter((t) => t.id !== tabId)
          if (nextTabs.length === 0) {
            return {
              rightTabs: [],
              activeRightTabId: null,
              isRightFullscreen: false,
            }
          }
          const nextActive =
            state.activeRightTabId === tabId
              ? nextTabs[nextTabs.length - 1].id
              : state.activeRightTabId
          return {
            rightTabs: nextTabs,
            activeRightTabId: nextActive,
          }
        }),
      closeRightPanel: () =>
        set({
          rightTabs: [],
          activeRightTabId: null,
          isRightFullscreen: false,
        }),
      toggleRightFullscreen: () =>
        set((state) => ({ isRightFullscreen: !state.isRightFullscreen })),
      setRightFullscreen: (fullscreen) => set({ isRightFullscreen: fullscreen }),
      toggleSidebarCollapsed: () =>
        set((state) => ({ isSidebarCollapsed: !state.isSidebarCollapsed })),
      setRightPanelWidth: (width) =>
        set({
          rightPanelWidth: Math.min(
            MAX_RIGHT_WIDTH,
            Math.max(MIN_RIGHT_WIDTH, Math.round(width * 10) / 10)
          ),
        }),
      toggleTheme: () =>
        set((state) => ({ theme: state.theme === 'light' ? 'dark' : 'light' })),
      setWeaknessAdaptiveEnabled: (enabled) =>
        set({ weaknessAdaptiveEnabled: enabled }),
      toggleWeaknessAdaptive: () =>
        set((state) => ({ weaknessAdaptiveEnabled: !state.weaknessAdaptiveEnabled })),
      setConsolidationMaxQuestions: (limit) =>
        set({
          consolidationMaxQuestions: Math.min(100, Math.max(10, Math.round(limit) || 15)),
        }),
    }),
    {
      name: 'doc2drill-workspace-storage-v2',
      partialize: (state) => {
        const { pendingJumpTarget, ...persisted } = state
        void pendingJumpTarget
        return persisted
      },
    }
  )
)
