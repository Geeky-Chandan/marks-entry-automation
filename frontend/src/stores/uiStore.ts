import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export interface Toast {
  id: number
  tone: 'success' | 'error' | 'info'
  message: string
}

interface UiState {
  sidebarOpen: boolean
  denseTables: boolean
  toasts: Toast[]
  toggleSidebar: () => void
  setSidebar: (open: boolean) => void
  toggleDensity: () => void
  pushToast: (tone: Toast['tone'], message: string) => void
  dismissToast: (id: number) => void
}

let toastId = 0

export const useUiStore = create<UiState>()(
  persist(
    (set) => ({
      sidebarOpen: false,
      denseTables: false,
      toasts: [],
      toggleSidebar: () => set((state) => ({ sidebarOpen: !state.sidebarOpen })),
      setSidebar: (open) => set({ sidebarOpen: open }),
      toggleDensity: () => set((state) => ({ denseTables: !state.denseTables })),
      pushToast: (tone, message) => {
        toastId += 1
        const id = toastId
        set((state) => ({ toasts: [...state.toasts, { id, tone, message }] }))
        window.setTimeout(() => {
          set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) }))
        }, 5200)
      },
      dismissToast: (id) =>
        set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) })),
    }),
    {
      name: 'marks-entry-ui',
      partialize: (state) => ({ denseTables: state.denseTables }) as UiState,
    },
  ),
)
