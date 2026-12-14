import axios, { AxiosError } from 'axios'

import { useAuthStore } from '../stores/authStore'

export const api = axios.create({
  baseURL: '/api',
  timeout: 60000,
})

api.interceptors.request.use((config) => {
  const token = useAuthStore.getState().token
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  (response) => response,
  (error: AxiosError) => {
    if (error.response?.status === 401 && useAuthStore.getState().token) {
      useAuthStore.getState().signOut()
      window.location.hash = '#/login'
    }
    return Promise.reject(error)
  },
)

/** HTTP status of a failed request, or undefined when no response came back. */
export function errorStatus(error: unknown): number | undefined {
  return axios.isAxiosError(error) ? error.response?.status : undefined
}

/** The request gave up waiting (its `timeout` passed) before the server answered. */
export function isTimeout(error: unknown): boolean {
  return axios.isAxiosError(error) && !error.response
    && (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT')
}

/** Turn an axios failure into the message the API actually sent. */
export function errorMessage(error: unknown, fallback = 'Something went wrong.'): string {
  if (axios.isAxiosError(error)) {
    const body = error.response?.data as
      { message?: unknown; detail?: unknown } | undefined
    if (typeof body?.message === 'string') return body.message
    const detail = body?.detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { msg?: string }
      if (first?.msg) return first.msg
    }
    if (error.code === 'ERR_NETWORK') {
      return 'Cannot reach the API. Check that the backend is running on port 8000.'
    }
    return error.message || fallback
  }
  if (error instanceof Error) return error.message
  return fallback
}
