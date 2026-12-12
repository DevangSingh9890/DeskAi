import { useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import {
  acceptHumanConversation,
  generateHumanSupportSummary,
  getCachedHumanConversation,
  getHandoffErrorMessage,
  resolveHumanConversation,
  sendHumanMessage,
} from '../services/handoffService'
import { useHumanConversationRealtime } from '../hooks/useHumanConversationRealtime'
import type { HandoffTicketSummary, HumanChatMessage } from '../types/handoff'

interface HumanConversationChatProps {
  conversationId: string | null
  displayId: string
  onMessagesLoaded: (conversationId: string, messages: HumanChatMessage[]) => void
  onUpdated: () => void
  mobileChatOpen: boolean
  onMobileBack: () => void
  isActive: boolean
}

function contextValue(context: Record<string, unknown>, key: string): unknown {
  return context[key]
}

function formatContextValue(value: unknown, fallback: string): string {
  if (typeof value === 'string') return value || fallback
  if (value === null || value === undefined) return fallback
  if (Array.isArray(value)) {
    const items = value
      .map((item) => formatContextValue(item, ''))
      .filter(Boolean)
    return items.length ? items.join('\n') : fallback
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value).map(
      ([key, item]) =>
        `${key.replace(/_/g, ' ')}: ${formatContextValue(item, '—')}`,
    )
    return entries.length ? entries.join('\n') : fallback
  }
  return String(value)
}

export function HumanConversationChat({
  conversationId,
  displayId,
  onMessagesLoaded,
  onUpdated,
  mobileChatOpen,
  onMobileBack,
  isActive,
}: HumanConversationChatProps) {
  const { detail, setDetail, error, setError } =
    useHumanConversationRealtime(conversationId, 'agent', isActive)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [detailsOpen, setDetailsOpen] = useState(false)
  const [summaryLoadingId, setSummaryLoadingId] = useState<string | null>(null)
  const [summaries, setSummaries] = useState<
    Record<string, HandoffTicketSummary>
  >({})
  const [summaryErrors, setSummaryErrors] = useState<Record<string, string>>({})
  const historyRef = useRef<HTMLDivElement>(null)
  const endRef = useRef<HTMLDivElement>(null)
  const shouldAutoScroll = useRef(true)

  useEffect(() => {
    if (conversationId && detail) {
      onMessagesLoaded(conversationId, detail.messages)
    }
  }, [conversationId, detail, onMessagesLoaded])

  useEffect(() => {
    shouldAutoScroll.current = true
    setDetailsOpen(false)
  }, [conversationId])

  useEffect(() => {
    if (!detailsOpen) return
    function handleEscape(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') setDetailsOpen(false)
    }
    window.addEventListener('keydown', handleEscape)
    return () => window.removeEventListener('keydown', handleEscape)
  }, [detailsOpen])

  const cachedDetail = conversationId
    ? getCachedHumanConversation(conversationId)
    : undefined
  const currentDetail =
    detail?.conversation.conversation_id === conversationId
      ? detail
      : cachedDetail ?? null
  const messages = currentDetail?.messages ?? []
  const latestMessageId = messages[messages.length - 1]?.id

  useEffect(() => {
    if (shouldAutoScroll.current) {
      endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
    }
  }, [conversationId, latestMessageId])

  if (!conversationId) {
    return <section className="human-conversation-empty">Select a conversation to view its history.</section>
  }
  const activeConversationId = conversationId

  async function handleAccept() {
    setBusy(true)
    setError(null)
    try {
      const updated = await acceptHumanConversation(activeConversationId, 'Support Engineer')
      onUpdated()
      setDetail((current) =>
        current ? { ...current, conversation: updated } : current,
      )
    } catch (acceptError: unknown) {
      setError(getHandoffErrorMessage(acceptError))
    } finally {
      setBusy(false)
    }
  }

  async function handleResolve() {
    setBusy(true)
    setError(null)
    try {
      const updated = await resolveHumanConversation(activeConversationId)
      onUpdated()
      setDetail((current) =>
        current ? { ...current, conversation: updated } : current,
      )
    } catch (resolveError: unknown) {
      setError(getHandoffErrorMessage(resolveError))
    } finally {
      setBusy(false)
    }
  }

  async function handleGenerateSummary() {
    if (summaryLoadingId === activeConversationId) return
    setSummaryLoadingId(activeConversationId)
    setSummaryErrors((current) => {
      const next = { ...current }
      delete next[activeConversationId]
      return next
    })
    try {
      const summary = await generateHumanSupportSummary(activeConversationId)
      setSummaries((current) => ({
        ...current,
        [activeConversationId]: summary,
      }))
      setDetailsOpen(true)
    } catch (summaryError: unknown) {
      setSummaryErrors((current) => ({
        ...current,
        [activeConversationId]: getHandoffErrorMessage(summaryError),
      }))
      setDetailsOpen(true)
    } finally {
      setSummaryLoadingId((current) =>
        current === activeConversationId ? null : current,
      )
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const message = draft.trim()
    if (!message || busy) return
    setBusy(true)
    setError(null)
    try {
      const sentMessage = await sendHumanMessage(activeConversationId, 'agent', message)
      setDetail((current) => {
        if (!current || current.conversation.conversation_id !== activeConversationId) {
          return current
        }
        return current.messages.some((item) => item.id === sentMessage.id)
          ? current
          : { ...current, messages: [...current.messages, sentMessage] }
      })
      onMessagesLoaded(activeConversationId, [sentMessage])
      setDraft('')
      onUpdated()
    } catch (sendError: unknown) {
      setError(getHandoffErrorMessage(sendError))
    } finally {
      setBusy(false)
    }
  }

  function handleComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (
      event.key === 'Enter' &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault()
      event.currentTarget.form?.requestSubmit()
    }
  }

  function handleHistoryScroll() {
    const history = historyRef.current
    if (!history) return
    shouldAutoScroll.current =
      history.scrollHeight - history.scrollTop - history.clientHeight < 80
  }

  const conversation = currentDetail?.conversation
  const activeSummary = conversationId ? summaries[conversationId] : undefined
  const activeSummaryError = conversationId
    ? summaryErrors[conversationId]
    : undefined
  const ticketData = conversation ? contextValue(conversation.context, 'ticket_data') : null
  const classification = conversation ? contextValue(conversation.context, 'classification') : null
  const knowledgeSources = conversation ? contextValue(conversation.context, 'knowledge_sources') : null
  const troubleshooting = conversation
    ? contextValue(conversation.context, 'troubleshooting')
    : null
  const subcategory =
    classification && typeof classification === 'object'
      ? contextValue(classification as Record<string, unknown>, 'subcategory')
      : null
  const escalationInfo =
    troubleshooting && typeof troubleshooting === 'object'
      ? contextValue(troubleshooting as Record<string, unknown>, 'escalation_recommendation')
      : troubleshooting
  const transferInfo = conversation
    ? contextValue(conversation.context, 'transfer_information') ??
      contextValue(conversation.context, 'transfer') ??
      contextValue(conversation.context, 'escalation_reason') ??
      'Transferred from DeskAI'
    : '—'
  const initialHistoryEnd = messages.findIndex(
    (message) =>
      message.sender_type === 'system' &&
      message.message.startsWith('Human support request created.'),
  )
  const renderedMessages = messages.map((message, index) => {
    const role =
      message.sender_type === 'agent' &&
      initialHistoryEnd !== -1 &&
      index < initialHistoryEnd
        ? 'ai'
        : message.sender_type
    const previousMessage = messages[index - 1]
    const previousRole =
      previousMessage?.sender_type === 'agent' &&
      initialHistoryEnd !== -1 &&
      index - 1 < initialHistoryEnd
        ? 'ai'
        : previousMessage?.sender_type
    const closeTogether =
      previousMessage &&
      Date.parse(message.created_at) - Date.parse(previousMessage.created_at) < 5 * 60 * 1000

    return {
      message,
      role,
      grouped: role === previousRole && closeTogether,
    }
  })

  return (
    <section className={`human-conversation-chat${mobileChatOpen ? ' human-conversation-chat--mobile-open' : ''}`} aria-label="Human support chat window">
      <div className="human-conversation-chat__main">
        <header className="human-conversation-chat__header">
          <button
            type="button"
            className="human-conversation-chat__back"
            aria-label="Back to queue"
            onClick={onMobileBack}
          >
            ←
          </button>
          <div className="human-conversation-chat__title">
            <p className="ticket-eyebrow">HUMAN SUPPORT</p>
            <h3>{displayId}</h3>
            <p>
              {conversation?.category ?? 'Loading'}
              {' · '}Assigned to {conversation?.assigned_agent ?? '—'}
            </p>
          </div>
          <div className="human-conversation-chat__actions">
            <button
              type="button"
              className="human-summary-button"
              disabled={summaryLoadingId === conversationId}
              onClick={() => void handleGenerateSummary()}
            >
              <span aria-hidden="true">✨</span>{' '}
              {summaryLoadingId === conversationId
                ? 'Generating summary...'
                : 'Generate Summary'}
            </button>
            {conversation?.status === 'Pending' || conversation?.status === 'Waiting' ? (
              <button type="button" disabled={busy} onClick={() => void handleAccept()}>
                {busy ? 'Accepting…' : 'Accept'}
              </button>
            ) : conversation &&
              conversation.status !== 'Resolved' &&
              conversation.status !== 'Closed' ? (
              <button className="human-resolve-button" type="button" disabled={busy} onClick={() => void handleResolve()}>
                Resolve
              </button>
            ) : null}
            <button
              className="human-conversation-chat__details-button"
              type="button"
              aria-expanded={detailsOpen}
              onClick={() => setDetailsOpen(true)}
            >
              <span aria-hidden="true">ⓘ</span> Details
            </button>
          </div>
        </header>
        {error && <p className="human-admin-error" role="alert">{error}</p>}
        <div
          className="human-conversation-history"
          ref={historyRef}
          onScroll={handleHistoryScroll}
          aria-live="polite"
        >
          {renderedMessages.map(({ message, role, grouped }) => {
            if (role === 'system') {
              const isHistoricalResolutionSaved = message.message.startsWith(
                'Historical Resolution Saved',
              )
              const confirmation = message.message.replace(
                /^Historical Resolution Saved\s*-\s*/,
                '',
              )
              return (
                <div
                  className={`human-admin-system-event${
                    isHistoricalResolutionSaved
                      ? ' human-admin-system-event--success'
                      : ''
                  }`}
                  key={message.id}
                  role="status"
                >
                  {isHistoricalResolutionSaved ? (
                    <>
                      <span aria-hidden="true">✓</span>
                      <div className="human-admin-system-event__content">
                        <strong>Historical Resolution Learned</strong>
                        <span>
                          {confirmation ||
                            'DeskAI has learned from this incident. Future users can benefit from this resolution.'}
                        </span>
                      </div>
                    </>
                  ) : (
                    <span>{message.message}</span>
                  )}
                  <time dateTime={message.created_at}>
                    {new Date(message.created_at).toLocaleTimeString([], {
                      hour: 'numeric',
                      minute: '2-digit',
                    })}
                  </time>
                </div>
              )
            }

            return (
            <article
              className={`human-admin-message human-admin-message--${role}${grouped ? ' human-admin-message--grouped' : ''}`}
              key={message.id}
            >
              {!grouped && (
                <span className={`human-admin-avatar human-admin-avatar--${role}`} aria-hidden="true">
                  {role === 'ai' ? 'AI' : role === 'agent' ? 'SE' : 'U'}
                </span>
              )}
              <div className="human-admin-message__content">
              <div className="human-admin-message__byline">
                <strong>
                  {role === 'ai'
                    ? 'DeskAI Assistant'
                    : role === 'agent'
                      ? conversation?.assigned_agent ?? 'Support Engineer'
                      : role === 'system'
                        ? 'System'
                        : 'User'}
                </strong>
                <time
                  dateTime={message.created_at}
                  title={new Date(message.created_at).toLocaleString()}
                >
                  {new Date(message.created_at).toLocaleTimeString([], {
                    hour: 'numeric',
                    minute: '2-digit',
                  })}
                </time>
              </div>
              <p>{message.message}</p>
              </div>
            </article>
            )
          })}
          {!currentDetail && <p className="human-queue-empty">Loading conversation…</p>}
          <div ref={endRef} />
        </div>
        {conversation &&
          conversation.status !== 'Resolved' &&
          conversation.status !== 'Closed' &&
          conversation.status !== 'Pending' &&
          conversation.status !== 'Waiting' && (
            <form className="human-admin-composer" onSubmit={(event) => void handleSubmit(event)}>
              <div className="human-admin-composer__box">
                <button type="button" className="human-admin-composer__attach" aria-label="Attach file" title="Attachment support is managed by the existing chat workflow" disabled>
                  <span aria-hidden="true">＋</span>
                </button>
                <textarea
                  aria-label="Reply to user"
                  placeholder="Write a reply…"
                  value={draft}
                  maxLength={4000}
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={handleComposerKeyDown}
                  rows={1}
                  disabled={busy}
                />
                <button type="submit" className="human-admin-composer__send" disabled={!draft.trim() || busy}>
                  {busy ? 'Sending…' : 'Send'}
                </button>
              </div>
              <span className="human-admin-composer__hint">Enter to send · Shift + Enter for a new line</span>
            </form>
          )}
      </div>
      <div
        className={`human-details-backdrop${detailsOpen ? ' human-details-backdrop--open' : ''}`}
        aria-hidden="true"
        onClick={() => setDetailsOpen(false)}
      />
      <aside
        className={`human-details-drawer${detailsOpen ? ' human-details-drawer--open' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label="Case details"
        aria-hidden={!detailsOpen}
      >
        <header className="human-details-drawer__header">
          <div>
            <p className="ticket-eyebrow">CASE OVERVIEW</p>
            <h4>Details</h4>
          </div>
          <button type="button" aria-label="Close details" onClick={() => setDetailsOpen(false)}>×</button>
        </header>
        <div className="human-details-drawer__body">
          <section className="human-details-card human-summary-card">
            <h5><span aria-hidden="true">✨</span> AI Ticket Summary</h5>
            {summaryLoadingId === conversationId ? (
              <p className="human-summary-loading" role="status">
                Generating ticket summary...
              </p>
            ) : activeSummaryError ? (
              <p className="human-summary-error" role="alert">
                Unable to generate summary. Please try again.
              </p>
            ) : activeSummary ? (
              <div className="human-summary-content">
                <div>
                  <strong>Issue Summary</strong>
                  <p>{activeSummary.issue_summary}</p>
                </div>
                <div>
                  <strong>Category and Priority</strong>
                  <p>{activeSummary.category_and_priority}</p>
                </div>
                <div>
                  <strong>Troubleshooting Attempted</strong>
                  {activeSummary.troubleshooting_attempted.length ? (
                    <ul>
                      {activeSummary.troubleshooting_attempted.map((item, index) => (
                        <li key={`${conversationId}-tried-${index}`}>{item}</li>
                      ))}
                    </ul>
                  ) : (
                    <p>Not available in the conversation</p>
                  )}
                </div>
                <div>
                  <strong>Human Agent Actions</strong>
                  {activeSummary.human_agent_actions.length ? (
                    <ul>
                      {activeSummary.human_agent_actions.map((item, index) => (
                        <li key={`${conversationId}-action-${index}`}>{item}</li>
                      ))}
                    </ul>
                  ) : (
                    <p>Not available in the conversation</p>
                  )}
                </div>
                <div>
                  <strong>Current Status</strong>
                  <p>{activeSummary.current_status}</p>
                </div>
                <div>
                  <strong>Recommended Next Action</strong>
                  <p>{activeSummary.recommended_next_action}</p>
                </div>
              </div>
            ) : (
              <p className="human-summary-empty">
                Generate a summary to review the issue and next action.
              </p>
            )}
          </section>
          <section className="human-details-card">
            <h5>Ticket</h5>
            <dl>
              <div><dt>Ticket number</dt><dd>{displayId}</dd></div>
              <div><dt>Ticket ID</dt><dd>{conversation?.ticket_id ?? 'No linked ticket'}</dd></div>
              <div><dt>Category</dt><dd>{conversation?.category ?? '—'}</dd></div>
              <div><dt>Subcategory</dt><dd>{formatContextValue(subcategory, '—')}</dd></div>
              <div><dt>Priority</dt><dd>{conversation?.priority ?? '—'}</dd></div>
              <div><dt>Status</dt><dd>{conversation?.status === 'Waiting' ? 'Pending' : conversation?.status ?? '—'}</dd></div>
              <div><dt>Assigned engineer</dt><dd>{conversation?.assigned_agent ?? 'Unassigned'}</dd></div>
              <div><dt>Created date</dt><dd>{conversation ? new Date(conversation.created_at).toLocaleString() : '—'}</dd></div>
            </dl>
          </section>
          <section className="human-details-card">
            <h5>Classification</h5>
            <dl>
              <div><dt>Type</dt><dd>{formatContextValue(classification, 'Not available')}</dd></div>
              <div><dt>Knowledge references</dt><dd>{Array.isArray(knowledgeSources) && knowledgeSources.length ? knowledgeSources.join(', ') : 'None retrieved'}</dd></div>
            </dl>
          </section>
          <section className="human-details-card">
            <h5>Escalation information</h5>
            <dl>
              <div><dt>Escalation</dt><dd>{formatContextValue(escalationInfo, 'No escalation information')}</dd></div>
            </dl>
          </section>
          <section className="human-details-card">
            <h5>Transfer information</h5>
            <dl>
              <div><dt>Transfer</dt><dd>{formatContextValue(transferInfo, 'No transfer information')}</dd></div>
              <div><dt>Case status</dt><dd>{formatContextValue(ticketData, 'No ticket data')}</dd></div>
            </dl>
          </section>
        </div>
      </aside>
    </section>
  )
}
