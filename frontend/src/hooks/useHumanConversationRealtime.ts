import { useEffect, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import {
  getHandoffErrorMessage,
  getHumanConversation,
  getHumanConversationWebSocketUrl,
} from '../services/handoffService'
import type {
  HumanChatMessage,
  HumanConversation,
  HumanConversationDetail,
} from '../types/handoff'

interface UseHumanConversationRealtimeResult {
  detail: HumanConversationDetail | null
  setDetail: Dispatch<SetStateAction<HumanConversationDetail | null>>
  error: string | null
  setError: Dispatch<SetStateAction<string | null>>
  connected: boolean
}

function isHumanChatMessage(value: unknown): value is HumanChatMessage {
  if (typeof value !== 'object' || value === null) return false
  const message = value as Record<string, unknown>
  return (
    typeof message.id === 'number' &&
    typeof message.conversation_id === 'string' &&
    (message.sender_type === 'user' ||
      message.sender_type === 'agent' ||
      message.sender_type === 'system') &&
    typeof message.message === 'string' &&
    typeof message.created_at === 'string'
  )
}

function isHumanConversation(value: unknown): value is HumanConversation {
  if (typeof value !== 'object' || value === null) return false
  const conversation = value as Record<string, unknown>
  return (
    typeof conversation.id === 'number' &&
    typeof conversation.conversation_id === 'string' &&
    (conversation.status === 'Pending' ||
      conversation.status === 'Waiting' ||
      conversation.status === 'Assigned' ||
      conversation.status === 'In Progress' ||
      conversation.status === 'Resolved' ||
      conversation.status === 'Closed') &&
    typeof conversation.priority === 'string' &&
    typeof conversation.category === 'string' &&
    typeof conversation.context === 'object' &&
    conversation.context !== null &&
    !Array.isArray(conversation.context) &&
    typeof conversation.created_at === 'string' &&
    typeof conversation.updated_at === 'string' &&
    (conversation.ticket_id === null ||
      typeof conversation.ticket_id === 'string') &&
    (conversation.assigned_agent === null ||
      typeof conversation.assigned_agent === 'string')
  )
}

function mergeDetails(
  current: HumanConversationDetail | null,
  incoming: HumanConversationDetail,
): HumanConversationDetail {
  if (
    current?.conversation.conversation_id !==
    incoming.conversation.conversation_id
  ) {
    return incoming
  }
  const messages = new Map<number, HumanChatMessage>()
  for (const message of [...incoming.messages, ...current.messages]) {
    messages.set(message.id, message)
  }
  return {
    ...incoming,
    messages: [...messages.values()].sort(
      (left, right) =>
        Date.parse(left.created_at) - Date.parse(right.created_at) ||
        left.id - right.id,
    ),
  }
}

export function useHumanConversationRealtime(
  conversationId: string | null,
  participant: 'user' | 'agent',
  enabled = true,
): UseHumanConversationRealtimeResult {
  const [detail, setDetail] = useState<HumanConversationDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [connected, setConnected] = useState(false)

  useEffect(() => {
    if (!conversationId || !enabled) {
      setConnected(false)
      return
    }

    const id = conversationId
    let active = true
    let socket: WebSocket | null = null
    let reconnectTimer: number | undefined
    let fallbackTimer: number | undefined
    let reconnectDelay = 1000
    let isConnected = false

    setDetail(null)
    setError(null)

    async function refreshConversation() {
      try {
        const incoming = await getHumanConversation(id, true)
        if (active) {
          setDetail((current) => mergeDetails(current, incoming))
          setError(null)
        }
      } catch (refreshError: unknown) {
        if (active) setError(getHandoffErrorMessage(refreshError))
      }
    }

    function scheduleFallbackPoll() {
      if (!active || isConnected || fallbackTimer !== undefined) return
      fallbackTimer = window.setTimeout(() => {
        fallbackTimer = undefined
        if (active && !isConnected) {
          void refreshConversation().finally(scheduleFallbackPoll)
        }
      }, 5000)
    }

    function scheduleReconnect() {
      if (!active || reconnectTimer !== undefined) return
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = undefined
        connect()
      }, reconnectDelay)
      reconnectDelay = Math.min(Math.round(reconnectDelay * 1.8), 15000)
    }

    function connect() {
      if (!active) return
      try {
        socket = new WebSocket(getHumanConversationWebSocketUrl(id, participant))
      } catch (socketError: unknown) {
        setError(getHandoffErrorMessage(socketError))
        scheduleFallbackPoll()
        scheduleReconnect()
        return
      }

      socket.onopen = () => {
        isConnected = true
        reconnectDelay = 1000
        setConnected(true)
        if (fallbackTimer !== undefined) {
          window.clearTimeout(fallbackTimer)
          fallbackTimer = undefined
        }
        void refreshConversation()
      }

      socket.onmessage = (event: MessageEvent<string>) => {
        try {
          const payload: unknown = JSON.parse(event.data)
          if (typeof payload !== 'object' || payload === null || !('type' in payload)) {
            return
          }
          if (
            payload.type === 'message.created' &&
            'message' in payload &&
            isHumanChatMessage(payload.message)
          ) {
            const incomingMessage = payload.message
            if (incomingMessage.conversation_id !== id) return
            setDetail((current) => {
              if (!current) {
                void refreshConversation()
                return current
              }
              if (current.conversation.conversation_id !== id ||
                current.messages.some((message) => message.id === incomingMessage.id)) {
                return current
              }
              return {
                ...current,
                messages: [...current.messages, incomingMessage].sort(
                  (left, right) =>
                    Date.parse(left.created_at) - Date.parse(right.created_at) ||
                    left.id - right.id,
                ),
              }
            })
          } else if (
            payload.type === 'conversation.updated' &&
            'conversation' in payload
          ) {
            const incomingConversation = payload.conversation
            if (
              isHumanConversation(incomingConversation) &&
              incomingConversation.conversation_id === id
            ) {
              setDetail((current) =>
                current?.conversation.conversation_id === id
                  ? { ...current, conversation: incomingConversation }
                  : current,
              )
            }
          } else if (
            payload.type === 'conversation.closed' &&
            'conversation' in payload &&
            'message' in payload
          ) {
            const incomingConversation = payload.conversation
            const closingMessage = payload.message
            if (
              isHumanConversation(incomingConversation) &&
              incomingConversation.conversation_id === id &&
              isHumanChatMessage(closingMessage) &&
              closingMessage.conversation_id === id
            ) {
              setDetail((current) => {
                  if (!current) {
                    void refreshConversation()
                    return current
                  }
                  return {
                    ...current,
                    conversation: incomingConversation,
                    messages: current.messages.some(
                      (message) => message.id === closingMessage.id,
                    )
                      ? current.messages
                      : [...current.messages, closingMessage].sort(
                          (left, right) =>
                            Date.parse(left.created_at) -
                              Date.parse(right.created_at) ||
                            left.id - right.id,
                        ),
                  }
              })
            }
          }
        } catch (parseError: unknown) {
          console.warn('Ignoring an invalid human support websocket event.', parseError)
        }
      }

      socket.onclose = () => {
        isConnected = false
        setConnected(false)
        scheduleFallbackPoll()
        scheduleReconnect()
      }
    }

    connect()
    return () => {
      active = false
      if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
      if (fallbackTimer !== undefined) window.clearTimeout(fallbackTimer)
      socket?.close()
      setConnected(false)
    }
  }, [conversationId, enabled, participant])

  return { detail, setDetail, error, setError, connected }
}
