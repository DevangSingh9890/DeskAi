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
} from '../types/handoff'

const conversationsCacheKey = 'admin:human-conversations'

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
