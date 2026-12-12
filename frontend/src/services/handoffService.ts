import axios from 'axios'
import { api } from './api'
import {
  fetchCachedData,
  getCachedData,
  invalidateCachedData,
} from './dataCache'
import type {
  CreateHandoffRequest,
  HumanChatMessage,
  HumanConversation,
  HumanConversationDetail,
  HumanConversationSummary,
  HandoffTicketSummary,
} from '../types/handoff'

const conversationsCacheKey = 'admin:human-conversations'
const supportHistoryStorageKey = 'deskai-human-support-history'
export const supportHistoryUpdatedEvent = 'deskai-human-support-history-updated'

export function getCachedHumanConversations(): HumanConversationSummary[] | undefined {
  return getCachedData<HumanConversationSummary[]>(conversationsCacheKey)
}

export function getCachedHumanConversation(
  conversationId: string,
): HumanConversationDetail | undefined {
  return getCachedData<HumanConversationDetail>(
    `admin:human-conversation:${conversationId}`,
  )
}

export async function createHandoff(
  request: CreateHandoffRequest,
): Promise<HumanConversation> {
  const { data } = await api.post<HumanConversation>('/api/handoff/request', request)
  invalidateCachedData(conversationsCacheKey)
  return data
}

export function getHumanConversations(
  forceRefresh = false,
): Promise<HumanConversationSummary[]> {
  return fetchCachedData(
    conversationsCacheKey,
    async () => {
      const { data } = await api.get<HumanConversationSummary[]>('/api/handoff/requests')
      return data
    },
    forceRefresh,
  )
}

export async function acceptHumanConversation(
  conversationId: string,
  agentName: string,
): Promise<HumanConversation> {
  const { data } = await api.post<HumanConversation>(
    `/api/handoff/${encodeURIComponent(conversationId)}/accept`,
    { agent_name: agentName },
  )
  invalidateCachedData(conversationsCacheKey)
  invalidateCachedData(`admin:human-conversation:${conversationId}`)
  return data
}

export function getHumanConversation(
  conversationId: string,
  forceRefresh = false,
): Promise<HumanConversationDetail> {
  return fetchCachedData(
    `admin:human-conversation:${conversationId}`,
    async () => {
      const { data } = await api.get<HumanConversationDetail>(
        `/api/handoff/${encodeURIComponent(conversationId)}/messages`,
      )
      return data
    },
    forceRefresh,
  )
}

export async function getHumanConversationHistory(
  conversationIds: string[],
): Promise<HumanConversationDetail[]> {
  if (!conversationIds.length) return []
  const params = new URLSearchParams()
  conversationIds.forEach((id) => params.append('conversation_ids', id))
  const { data } = await api.get<HumanConversationDetail[]>(
    `/api/handoff/history?${params.toString()}`,
  )
  return data
}

export function getRememberedHumanConversationIds(): string[] {
  const value = window.localStorage.getItem(supportHistoryStorageKey)
  if (!value) return []
  try {
    const parsed: unknown = JSON.parse(value)
    if (!Array.isArray(parsed)) {
      console.warn('Ignoring invalid saved human support history.')
      return []
    }
    return [...new Set(parsed.filter(
      (id): id is string =>
        typeof id === 'string' && /^HUM-[A-F0-9]{8}$/.test(id),
    ))]
  } catch (error: unknown) {
    console.warn('Could not read saved human support history.', error)
    return []
  }
}

export function rememberHumanConversation(conversationId: string): void {
  const ids = getRememberedHumanConversationIds()
  if (!ids.includes(conversationId)) {
    window.localStorage.setItem(
      supportHistoryStorageKey,
      JSON.stringify([...ids, conversationId]),
    )
  }
  window.dispatchEvent(new Event(supportHistoryUpdatedEvent))
}

export function getHumanConversationWebSocketUrl(
  conversationId: string,
  participant: 'user' | 'agent',
): string {
  const url = new URL(
    api.defaults.baseURL ?? window.location.origin,
    window.location.origin,
  )
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  url.pathname = `/api/handoff/${encodeURIComponent(conversationId)}/ws`
  url.search = new URLSearchParams({ participant }).toString()
  return url.toString()
}

export async function sendHumanMessage(
  conversationId: string,
  senderType: 'user' | 'agent',
  message: string,
): Promise<HumanChatMessage> {
  const { data } = await api.post<HumanChatMessage>(
    `/api/handoff/${encodeURIComponent(conversationId)}/messages`,
    { sender_type: senderType, message },
  )
  invalidateCachedData(conversationsCacheKey)
  invalidateCachedData(`admin:human-conversation:${conversationId}`)
  return data
}

export async function resolveHumanConversation(
  conversationId: string,
): Promise<HumanConversation> {
  const { data } = await api.post<HumanConversation>(
    `/api/handoff/${encodeURIComponent(conversationId)}/resolve`,
  )
  invalidateCachedData(conversationsCacheKey)
  invalidateCachedData(`admin:human-conversation:${conversationId}`)
  return data
}

export async function generateHumanSupportSummary(
  conversationId: string,
): Promise<HandoffTicketSummary> {
  const { data } = await api.post<HandoffTicketSummary>(
    `/api/handoff/${encodeURIComponent(conversationId)}/summary`,
  )
  return data
}

export function getHandoffErrorMessage(error: unknown): string {
  if (
    typeof error === 'object' &&
    error !== null &&
    'response' in error &&
    typeof error.response === 'object' &&
    error.response !== null &&
    'data' in error.response &&
    typeof error.response.data === 'object' &&
    error.response.data !== null &&
    'detail' in error.response.data
  ) {
    const detail: unknown = error.response.data.detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      const messages = detail.flatMap((item: unknown) => {
        if (typeof item !== 'object' || item === null || !('msg' in item)) {
          return []
        }
        const message = typeof item.msg === 'string' ? item.msg : ''
        if (!message) return []
        const location =
          'loc' in item && Array.isArray(item.loc)
            ? item.loc.filter(
                (part: unknown): part is string | number =>
                  typeof part === 'string' || typeof part === 'number',
              )
            : []
        const field = location.slice(1).join('.')
        return [field ? `${field}: ${message}` : message]
      })
      if (messages.length) {
        return `The transfer request was rejected: ${messages.join('; ')}`
      }
    }
  }
  if (axios.isAxiosError(error) && !error.response) {
    return 'Could not reach the human support service. Check your connection and try again.'
  }
  return 'Human support is unavailable right now. Please try again.'
}

export function isHandoffNotFound(error: unknown): boolean {
  return axios.isAxiosError(error) && error.response?.status === 404
}
