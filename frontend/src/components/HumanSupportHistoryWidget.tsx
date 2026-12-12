import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  getHandoffErrorMessage,
  getHumanConversationHistory,
  getRememberedHumanConversationIds,
  supportHistoryUpdatedEvent,
} from '../services/handoffService'
import type {
  HumanChatMessage,
  HumanConversationDetail,
} from '../types/handoff'
import { formatServiceRequestId } from '../utils/handoff'

function messageRole(
  message: HumanChatMessage,
  index: number,
  messages: HumanChatMessage[],
): 'user' | 'deskai' | 'agent' | 'system' {
  if (message.sender_type !== 'agent') return message.sender_type
  const initialHistoryEnd = messages.findIndex(
    (item) =>
      item.sender_type === 'system' &&
      item.message.startsWith('Human support request created.'),
  )
  return initialHistoryEnd !== -1 && index < initialHistoryEnd
    ? 'deskai'
    : 'agent'
}

function chunks<T>(values: T[], size: number): T[][] {
  const result: T[][] = []
  for (let index = 0; index < values.length; index += size) {
    result.push(values.slice(index, index + size))
  }
  return result
}

export function HumanSupportHistoryWidget() {
  const [conversationIds, setConversationIds] = useState(
    getRememberedHumanConversationIds,
  )
  const [conversations, setConversations] = useState<HumanConversationDetail[]>([])
  const [selectedConversationId, setSelectedConversationId] = useState<string | null>(null)
  const [isOpen, setIsOpen] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const reload = useCallback(async () => {
    if (!conversationIds.length) {
      setConversations([])
      return
    }
    setIsLoading(true)
    setError(null)
    try {
      const results = await Promise.all(
        chunks(conversationIds, 100).map((ids) =>
          getHumanConversationHistory(ids),
        ),
      )
      const closedConversations = results.flat()
      setConversations(closedConversations)
      setSelectedConversationId((current) =>
        current && closedConversations.some(
          (item) => item.conversation.conversation_id === current,
        )
          ? current
          : closedConversations[0]?.conversation.conversation_id ?? null,
      )
    } catch (historyError: unknown) {
      setError(getHandoffErrorMessage(historyError))
    } finally {
      setIsLoading(false)
    }
  }, [conversationIds])

  useEffect(() => {
    function updateIds() {
      setConversationIds(getRememberedHumanConversationIds())
    }
    window.addEventListener(supportHistoryUpdatedEvent, updateIds)
    window.addEventListener('storage', updateIds)
    return () => {
      window.removeEventListener(supportHistoryUpdatedEvent, updateIds)
      window.removeEventListener('storage', updateIds)
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  useEffect(() => {
    if (!isOpen) return
    function handleEscape(event: KeyboardEvent) {
      if (event.key === 'Escape') setIsOpen(false)
    }
    window.addEventListener('keydown', handleEscape)
    return () => window.removeEventListener('keydown', handleEscape)
  }, [isOpen])

  const selectedConversation = useMemo(
    () =>
      conversations.find(
        (item) =>
          item.conversation.conversation_id === selectedConversationId,
      ) ?? null,
    [conversations, selectedConversationId],
  )
  if (!conversations.length && !isLoading && !error) return null

  return (
    <div className="human-support-history">
      <button
        className="human-support-history__launcher"
        type="button"
        onClick={() => setIsOpen(true)}
        aria-label="Open previous support chats"
      >
        <span aria-hidden="true">▤</span>
        Previous Support Chats
        {conversations.length > 0 && (
          <span className="human-support-history__count">
            {conversations.length}
          </span>
        )}
      </button>
      {isOpen && (
        <div className="human-support-history__backdrop" role="presentation">
          <section
            className="human-support-history__panel"
            role="dialog"
            aria-modal="true"
            aria-label="Previous support chats"
          >
            <header className="human-support-history__header">
              <div>
                <span>SUPPORT REFERENCE</span>
                <h2>Previous support chats</h2>
              </div>
              <button
                type="button"
                aria-label="Close support history"
                onClick={() => setIsOpen(false)}
              >
                ×
              </button>
            </header>
            {error && (
              <div className="human-support-history__error" role="alert">
                <span>{error}</span>
                <button type="button" onClick={() => void reload()}>Retry</button>
              </div>
            )}
            {isLoading && !conversations.length && (
              <p className="human-support-history__empty">Loading your support history…</p>
            )}
            {!isLoading && !error && !conversations.length && (
              <p className="human-support-history__empty">
                No resolved support conversations were found.
              </p>
            )}
            {conversations.length > 0 && (
              <div className="human-support-history__content">
                <nav
                  className="human-support-history__list"
                  aria-label="Resolved conversations"
                >
                  {conversations.map((detail) => (
                    <button
                      type="button"
                      key={detail.conversation.conversation_id}
                      className={
                        detail.conversation.conversation_id === selectedConversationId
                          ? 'human-support-history__item human-support-history__item--selected'
                          : 'human-support-history__item'
                      }
                      onClick={() =>
                        setSelectedConversationId(
                          detail.conversation.conversation_id,
                        )
                      }
                    >
                      <strong>
                        {detail.ticket_number ??
                          detail.conversation.ticket_id ??
                          formatServiceRequestId(detail.conversation.id)}
                      </strong>
                      <span>{detail.conversation.category}</span>
                      <small>Resolved</small>
                    </button>
                  ))}
                </nav>
                {selectedConversation && (
                  <HistoryConversation detail={selectedConversation} />
                )}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  )
}

function HistoryConversation({
  detail,
}: {
  detail: HumanConversationDetail
}) {
  const { conversation, messages } = detail
  const ticketNumber =
    detail.ticket_number ??
    conversation.ticket_id ??
    formatServiceRequestId(conversation.id)
  const incidentNumber =
    detail.servicenow_incident_number ?? 'Not available'
  const resolvedAt = detail.resolved_at
    ? new Date(detail.resolved_at).toLocaleString()
    : 'Not available'

  return (
    <article className="human-support-history__conversation">
      <section className="human-support-history__meta">
        <h3>{ticketNumber}</h3>
        <dl>
          <div><dt>ServiceNow incident</dt><dd>{incidentNumber}</dd></div>
          <div><dt>Status</dt><dd>{conversation.status}</dd></div>
          <div><dt>Resolved</dt><dd>{resolvedAt}</dd></div>
          <div><dt>Agent</dt><dd>{conversation.assigned_agent ?? 'Not available'}</dd></div>
        </dl>
      </section>
      <div className="human-support-history__readonly" role="note">
        This conversation has been resolved and is available for reference only.
      </div>
      <div className="human-support-history__messages" aria-label="Conversation history">
        {messages.map((message, index) => {
          const role = messageRole(message, index, messages)
          return (
            <article
              className={`human-support-history__message human-support-history__message--${role}`}
              key={message.id}
            >
              <strong>
                {role === 'deskai'
                  ? 'DeskAI'
                  : role === 'agent'
                    ? conversation.assigned_agent ?? 'Human Agent'
                    : role === 'system'
                      ? 'Support update'
                      : 'You'}
              </strong>
              <p>{message.message}</p>
              <time dateTime={message.created_at}>
                {new Date(message.created_at).toLocaleString()}
              </time>
            </article>
          )
        })}
      </div>
    </article>
  )
}
