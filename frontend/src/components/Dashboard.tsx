import { useCallback, useEffect, useState } from 'react'
import { ChatContainer } from './ChatContainer'
import { ChatInput } from './ChatInput'
import {
  getChatErrorMessage,
  sendAgentChatMessage,
} from '../services/api'
import type { AgentRefinementContext, ChatMessage } from '../types/chat'
import type { Ticket, TicketCreateRequest, TicketPriority } from '../types/ticket'
import {
  approveTicket,
  createTicket,
  getTicketErrorMessage,
} from '../services/ticketService'
import {
  createHandoff,
  getHandoffErrorMessage,
  getHumanConversation,
  isHandoffNotFound,
  rememberHumanConversation,
} from '../services/handoffService'
import type { CreateHandoffRequest } from '../types/handoff'
import { HumanChatWidget } from './HumanChatWidget'
import { HumanSupportHistoryWidget } from './HumanSupportHistoryWidget'
import { HumanSupportPopup } from './HumanSupportPopup'
import { formatServiceRequestId } from '../utils/handoff'
import type { AppRoute } from '../types/navigation'
import '../human-support.css'

const greeting: ChatMessage = {
  id: 'welcome',
  role: 'assistant',
  content: "Hello, I'm your DeskAI Assistant. How can I help you today?",
  timestamp: new Date(),
}

function isTicketPriority(value: string | null | undefined): value is TicketPriority {
  return (
    value === 'Critical' ||
    value === 'High' ||
    value === 'Medium' ||
    value === 'Low'
  )
}

function getTicketDetails(message: ChatMessage): TicketCreateRequest | undefined {
  const classification = message.agentResponse?.classification
  const description = message.originalUserMessage ?? message.content
  if (
    !classification?.issue ||
    !classification.category ||
    !classification.subcategory ||
    !classification.assigned_group ||
    !isTicketPriority(classification.priority)
  ) {
    return undefined
  }

  return {
    title: classification.issue,
    description,
    priority: classification.priority,
    category: classification.category,
    subcategory: classification.subcategory,
    assigned_group: classification.assigned_group,
    created_by: 'user',
    impact: classification.impact ?? undefined,
    ai_recommendation:
      message.agentResponse?.ticket_recommendation?.reason ?? undefined,
    knowledge_sources: message.agentResponse?.knowledge_sources ?? [],
    similar_incidents: message.agentResponse?.similar_tickets ?? [],
  }
}

function buildHandoffTranscript(
  messages: CreateHandoffRequest['messages'],
  fallbackUserMessage: string | undefined,
  fallbackTimestamp: string,
): CreateHandoffRequest['messages'] | null {
  const latestUserMessage = [...messages]
    .reverse()
    .find((message) => message.role === 'user' && message.content.trim())
  const transcript = messages
    .filter((message) => message.content.trim())
    .slice(-500)
    .map((message) => ({
      ...message,
      content: message.content.trim().slice(0, 4000),
    }))

  if (!transcript.some((message) => message.role === 'user')) {
    const userContent = (
      latestUserMessage?.content ?? fallbackUserMessage
    )?.trim().slice(0, 4000)
    if (!userContent) return null
    if (transcript.length === 500) transcript.shift()
    transcript.unshift({
      role: 'user',
      content: userContent,
      timestamp: latestUserMessage?.timestamp ?? fallbackTimestamp,
      metadata: latestUserMessage?.metadata ?? {},
    })
  }

  return transcript.length ? transcript : null
}

function buildRefinementContext(
  messages: ChatMessage[],
): AgentRefinementContext {
  const conversationHistory = messages
    .filter((message) => message.id !== 'welcome')
    .slice(-10)
    .map((message) => ({
      role: message.role,
      content: message.content.slice(0, 2000),
      ...(message.satisfaction ? { satisfaction: message.satisfaction } : {}),
    }))

  const previousAnswer = [...messages]
    .reverse()
    .find(
      (message) =>
        message.role === 'assistant' &&
        message.satisfaction === 'not_helpful' &&
        message.agentResponse,
    )
  const response = previousAnswer?.agentResponse
  const originalQuestion = messages.find((message) => message.role === 'user')
  return {
    original_question:
      originalQuestion?.content ?? previousAnswer?.originalUserMessage ?? '',
    previous_response: previousAnswer?.content ?? '',
    conversation_history: conversationHistory,
    classification: response?.classification ?? {},
    troubleshooting: response?.troubleshooting ?? {},
    knowledge_sources: response?.knowledge_sources?.slice(0, 8) ?? [],
    knowledge_results:
      response?.knowledge_results?.slice(0, 4).map((item) => ({
        content: item.content.slice(0, 1200),
        metadata: item.metadata,
        score: item.score,
      })) ?? [],
    ticket_recommendation: response?.ticket_recommendation ?? null,
    similar_tickets: response?.similar_tickets?.slice(0, 5) ?? [],
      ticket_status: response?.ticket_status ?? null,
  }
}

interface DashboardProps {
  onNavigate: (destination: AppRoute) => void
}

interface LocalConversation {
  id: string
  title: string
  messages: ChatMessage[]
}

export function Dashboard({ onNavigate }: DashboardProps) {
  const [handoffConversationId, setHandoffConversationId] = useState<string | null>(null)
  const [handoffDisplayId, setHandoffDisplayId] = useState<string | null>(null)
  const [handoffTicket, setHandoffTicket] = useState<Ticket | null>(null)
  const [showHandoffPopup, setShowHandoffPopup] = useState(false)
  const [isHandoffPending, setIsHandoffPending] = useState(false)
  const [handoffError, setHandoffError] = useState<string | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([greeting])
  const [activeConversationId, setActiveConversationId] = useState('conversation-initial')
  const [conversations, setConversations] = useState<LocalConversation[]>([
    {
      id: 'conversation-initial',
      title: 'New conversation',
      messages: [greeting],
    },
  ])
  const [dissatisfactionCount, setDissatisfactionCount] = useState(0)
  const [awaitingClarification, setAwaitingClarification] = useState(false)
  const [draft, setDraft] = useState('')
  const [isChatLoading, setIsChatLoading] = useState(false)
  const [chatError, setChatError] = useState<string | null>(null)

  useEffect(() => {
    const firstQuestion = messages.find((message) => message.role === 'user')?.content
    const title = firstQuestion
      ? firstQuestion.length > 38
        ? `${firstQuestion.slice(0, 38).trimEnd()}…`
        : firstQuestion
      : 'New conversation'
    setConversations((current) =>
      current.map((conversation) =>
        conversation.id === activeConversationId
          ? { ...conversation, title, messages }
          : conversation,
      ),
    )
  }, [activeConversationId, messages])

  useEffect(() => {
    let active = true
    let timeoutId: number | undefined
    const storedConversationId = window.localStorage.getItem(
      'deskai-human-support-conversation',
    )
    if (!storedConversationId) return
    const savedConversationId = storedConversationId

    function clearStoredConversation() {
      if (
        window.localStorage.getItem('deskai-human-support-conversation') ===
        savedConversationId
      ) {
        window.localStorage.removeItem('deskai-human-support-conversation')
      }
    }

    async function restoreActiveConversation() {
      try {
        const detail = await getHumanConversation(savedConversationId)
        if (!active) return
        if (
          detail.conversation.status === 'Resolved' ||
          detail.conversation.status === 'Closed'
        ) {
          rememberHumanConversation(savedConversationId)
          clearStoredConversation()
          return
        }
        setHandoffConversationId(savedConversationId)
        setHandoffDisplayId(formatServiceRequestId(detail.conversation.id))
      } catch (error: unknown) {
        if (!active) return
        if (isHandoffNotFound(error)) {
          clearStoredConversation()
          return
        }
        timeoutId = window.setTimeout(
          () => void restoreActiveConversation(),
          2000,
        )
      }
    }

    void restoreActiveConversation()
    return () => {
      active = false
      if (timeoutId !== undefined) window.clearTimeout(timeoutId)
    }
  }, [])
  async function handleSend() {
    const message = draft.trim()
    if (!message || isChatLoading) return
    const isClarification = awaitingClarification
    const refinementContext = isClarification
      ? buildRefinementContext(messages)
      : undefined

    setMessages((currentMessages) => [
      ...currentMessages,
      {
        id: crypto.randomUUID(),
        role: 'user',
        content: message,
        timestamp: new Date(),
      },
    ])
    setDraft('')
    setChatError(null)
    setAwaitingClarification(false)
    setIsChatLoading(true)

    try {
      const result = await sendAgentChatMessage(message, refinementContext)
      const completedAt = new Date()
      setMessages((currentMessages) => [
        ...currentMessages,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          content: result.response ?? '',
          agentResponse: result,
          originalUserMessage: refinementContext
            ? `${refinementContext.original_question}\n\nClarification: ${message}`
            : message,
          timestamp: completedAt,
        },
      ])
    } catch (error: unknown) {
      setChatError(getChatErrorMessage(error))
      if (isClarification) setAwaitingClarification(true)
    } finally {
      setIsChatLoading(false)
    }
  }

  function handleAnswerFeedback(messageId: string, helpful: boolean) {
    const answer = messages.find(
      (message) => message.id === messageId && message.agentResponse,
    )
    if (!answer?.agentResponse) return

    setMessages((currentMessages) =>
      currentMessages.map((message) =>
        message.id === messageId
          ? { ...message, satisfaction: helpful ? 'helpful' : 'not_helpful' }
          : message,
      ),
    )

    if (helpful) {
      setDissatisfactionCount(0)
      setAwaitingClarification(false)
      return
    }

    const nextDissatisfactionCount = dissatisfactionCount + 1
    setDissatisfactionCount(nextDissatisfactionCount)
    if (nextDissatisfactionCount === 1) {
      setAwaitingClarification(true)
      setMessages((currentMessages) => [
        ...currentMessages,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          content:
            "I’m sorry the solution did not resolve the issue.\n\nPlease tell me what is still not working or provide additional details.",
          timestamp: new Date(),
        },
      ])
      return
    }

    setAwaitingClarification(false)
    setMessages((currentMessages) => [
      ...currentMessages,
      {
        id: crypto.randomUUID(),
        role: 'assistant',
        content:
          'I’m sorry, but I have not been able to resolve this issue.',
        agentResponse: answer.agentResponse,
        originalUserMessage:
          messages.find((message) => message.role === 'user')?.content ??
          answer.originalUserMessage ??
          answer.content,
        createdTicket: answer.createdTicket,
        timestamp: new Date(),
        handoffRecommended: true,
      },
    ])
  }

  async function handleHandoff(messageId: string) {
    if (isHandoffPending || handoffConversationId) return
    const sourceMessage = messages.find((message) => message.id === messageId)
    if (!sourceMessage?.agentResponse) return

    setIsHandoffPending(true)
    setHandoffError(null)
    try {
      let ticket = sourceMessage.createdTicket
      if (!ticket) {
        const ticketRequest = getTicketDetails(sourceMessage)
        if (!ticketRequest) {
          setHandoffError(
            'I could not prepare a support ticket from this conversation. Please try again.',
          )
          return
        }

        try {
          ticket = await createTicket(ticketRequest)
        } catch (error: unknown) {
          setHandoffError(
            `The support ticket could not be created: ${getTicketErrorMessage(error)}`,
          )
          return
        }
        setMessages((currentMessages) =>
          currentMessages.map((message) =>
            message.id === sourceMessage.id
              ? { ...message, createdTicket: ticket }
              : message,
          ),
        )
      }

      const conversationMessages: CreateHandoffRequest['messages'] = messages.map(
        (message) => ({
          role: message.role,
          content: message.content,
          timestamp: message.timestamp.toISOString(),
          metadata: {
            ...(message.agentResponse
              ? { agent_response: message.agentResponse }
              : {}),
            ...(message.classification
              ? { classification: message.classification }
              : {}),
            ...(message.originalUserMessage
              ? { original_user_message: message.originalUserMessage }
              : {}),
            ...(message.createdTicket
              ? { ticket_data: message.createdTicket }
              : {}),
            ...(message.id === sourceMessage.id && ticket
              ? { ticket_data: ticket }
              : {}),
            ...(message.satisfaction
              ? { satisfaction_feedback: message.satisfaction }
              : {}),
            ...(message.handoffRecommended
              ? { escalation_reason: 'Repeated negative answer feedback.' }
              : {}),
          },
        }),
      )
      const classification = sourceMessage.agentResponse.classification
      const transcript = buildHandoffTranscript(
        conversationMessages,
        sourceMessage.originalUserMessage,
        sourceMessage.timestamp.toISOString(),
      )
      if (!transcript) {
        setHandoffError(
          'The conversation does not contain a user message to transfer. Please send a message and try again.',
        )
        return
      }
      const payload: CreateHandoffRequest = {
        messages: transcript,
        context: {
          classification: classification ?? null,
          knowledge_sources: sourceMessage.agentResponse.knowledge_sources ?? [],
          knowledge_results: sourceMessage.agentResponse.knowledge_results ?? [],
          troubleshooting: sourceMessage.agentResponse.troubleshooting ?? null,
          ticket_recommendation:
            sourceMessage.agentResponse.ticket_recommendation ?? null,
          similar_tickets: sourceMessage.agentResponse.similar_tickets ?? [],
          ticket_data: ticket,
          dissatisfaction_count: dissatisfactionCount,
          feedback_history: messages
            .filter((message) => message.satisfaction)
            .map((message) => ({
              role: message.role,
              content: message.content,
              satisfaction: message.satisfaction,
            })),
          escalation_reason: 'The user marked two AI responses as not helpful.',
        },
        ticket_id: ticket?.ticket_id?.slice(0, 32) ?? null,
        priority: classification?.priority?.trim().slice(0, 20) || 'Medium',
        category: classification?.category?.trim().slice(0, 100) || 'Unclassified',
      }

      const created = await createHandoff(payload)
      window.localStorage.setItem(
        'deskai-human-support-conversation',
        created.conversation_id,
      )
      rememberHumanConversation(created.conversation_id)
      setHandoffConversationId(created.conversation_id)
      setHandoffDisplayId(formatServiceRequestId(created.id))
      setHandoffTicket(ticket)
      setShowHandoffPopup(true)
      setMessages((currentMessages) =>
        currentMessages.map((message) =>
          message.id === sourceMessage.id
            ? { ...message, handoffDismissed: true }
            : message,
        ),
      )
    } catch (error: unknown) {
      setHandoffError(getHandoffErrorMessage(error))
    } finally {
      setIsHandoffPending(false)
    }
  }

  function handleContinueWithAI(messageId: string) {
    setDissatisfactionCount(0)
    setAwaitingClarification(false)
    setMessages((currentMessages) =>
      currentMessages.map((message) =>
        message.id === messageId
          ? { ...message, handoffDismissed: true }
          : message,
      ),
    )
  }

  const handleHandoffClosed = useCallback((conversationId: string) => {
    rememberHumanConversation(conversationId)
    const storedConversationId = window.localStorage.getItem(
      'deskai-human-support-conversation',
    )
    if (storedConversationId === conversationId) {
      window.localStorage.removeItem('deskai-human-support-conversation')
    }
    setHandoffConversationId((currentId) =>
      currentId === conversationId ? null : currentId,
    )
    setHandoffDisplayId(null)
    setShowHandoffPopup(false)
  }, [])

  async function handleTicketDecision(
    messageId: string,
    approved: boolean,
  ): Promise<void> {
    const message = messages.find((candidate) => candidate.id === messageId)
    if (!message) return

    const approvalId = message.agentResponse?.ticket_recommendation?.approval_id
    const originalMessage = message.originalUserMessage ?? message.content
    const ticketDetails = getTicketDetails(message)
    setMessages((currentMessages) =>
      currentMessages.map((candidate) =>
        candidate.id === messageId
          ? {
              ...candidate,
              ticketApprovalState: approved ? 'approving' : 'rejecting',
              ticketApprovalError: undefined,
            }
          : candidate,
      ),
    )

    try {
      const result = await approveTicket({
        approved,
        message: originalMessage,
        ...(approvalId ? { approval_id: approvalId } : {}),
        ...(ticketDetails ? { ticket_details: ticketDetails } : {}),
      })

      if (approved && !result.ticket) {
        throw new Error('The ticket service did not return the created ticket.')
      }

      setMessages((currentMessages) =>
        currentMessages.map((candidate) =>
          candidate.id === messageId
            ? {
                ...candidate,
                ticketApprovalState: approved ? 'approved' : 'rejected',
                createdTicket: result.ticket ?? undefined,
                ticketApprovalError: undefined,
              }
            : candidate,
        ),
      )
    } catch (error: unknown) {
      setMessages((currentMessages) =>
        currentMessages.map((candidate) =>
          candidate.id === messageId
            ? {
                ...candidate,
                ticketApprovalState: 'failed',
                ticketApprovalError:
                  error instanceof Error && !('response' in error)
                    ? error.message
                    : getTicketErrorMessage(error),
              }
            : candidate,
        ),
      )
    }
  }

  function startNewChat() {
    const id = `conversation-${window.crypto.randomUUID()}`
    setConversations((current) => [
      { id, title: 'New conversation', messages: [greeting] },
      ...current,
    ])
    setActiveConversationId(id)
    setMessages([greeting])
    setDraft('')
    setChatError(null)
    setAwaitingClarification(false)
    setDissatisfactionCount(0)
  }

  function openConversation(conversation: LocalConversation) {
    setActiveConversationId(conversation.id)
    setMessages(conversation.messages)
    setDraft('')
    setChatError(null)
    setAwaitingClarification(false)
  }

  const recentConversations = conversations
    .filter(
      (conversation) =>
        conversation.title !== 'New conversation' ||
        conversation.id === activeConversationId,
    )
    .slice(0, 6)

  return (
    <div className="dashboard-shell dashboard-shell--app">
      <header className="dashboard-header">
        <button className="dashboard-brand" type="button" onClick={() => onNavigate('/assistant')}>
          <span className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 32 32">
              <path d="M16 3.5 19.1 12l8.4 4-8.4 3.1L16 28.5 12.9 19l-8.4-3 8.4-4L16 3.5Z" />
              <path d="m25.5 3 .9 2.6L29 6.5l-2.6.9-.9 2.6-.9-2.6-2.6-.9 2.6-.9.9-2.6Z" />
            </svg>
          </span>
          <div className="dashboard-brand-copy">
            <h1>DeskAI Assistant</h1>
            <p>Personal support workspace</p>
          </div>
        </button>
        <div className="dashboard-header-actions">
          <div className="workspace-avatar" aria-label="Demo workspace">D</div>
        </div>
      </header>

      <div className="app-shell-layout">
        <aside className="app-sidebar">
          <button className="new-chat-button" type="button" onClick={startNewChat} disabled={isChatLoading}>
            <span aria-hidden="true">＋</span> New chat
            <kbd>⌘ K</kbd>
          </button>

          <div className="app-sidebar-section">
            <div className="app-sidebar-section-heading">
              <p className="app-sidebar-label">RECENT CONVERSATIONS</p>
              <span>{recentConversations.length}</span>
            </div>
            <div className="recent-conversation-list">
              {recentConversations.map((conversation) => (
                <button
                  className={activeConversationId === conversation.id ? 'recent-conversation recent-conversation--active' : 'recent-conversation'}
                  type="button"
                  key={conversation.id}
                  onClick={() => openConversation(conversation)}
                  disabled={isChatLoading}
                  title={conversation.title}
                >
                  <span className="recent-conversation-icon" aria-hidden="true">◌</span>
                  <span>{conversation.title}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="app-sidebar-footer">
            <span className="workspace-avatar workspace-avatar--sidebar">D</span>
            <div><strong>Demo workspace</strong><span>Service desk</span></div>
            <span className="sidebar-footer-menu" aria-hidden="true">···</span>
          </div>
        </aside>

        <div
          className={`dashboard-workspace dashboard-workspace--chat-only${handoffConversationId ? ' dashboard-workspace--escalated' : ''}`}
        >
          <main className="chat-workspace">
              <ChatContainer
                messages={messages}
                historyMode={handoffConversationId !== null}
                isLoading={isChatLoading}
                error={chatError}
                onSelectSuggestion={setDraft}
                onTicketDecision={(messageId, approved) =>
                  void handleTicketDecision(messageId, approved)
                }
                onAnswerFeedback={handleAnswerFeedback}
                onHandoff={(messageId) => void handleHandoff(messageId)}
                onContinueWithAI={handleContinueWithAI}
                handoffPending={isHandoffPending}
                handoffError={handoffError}
                handoffExists={handoffConversationId !== null}
              />
              {!handoffConversationId && (
                <>
                  <ChatInput
                    value={draft}
                    isLoading={isChatLoading}
                    onChange={setDraft}
                    onSubmit={handleSend}
                  />
                  <p className="composer-privacy">
                    <svg viewBox="0 0 16 16" aria-hidden="true">
                      <rect x="3.5" y="7" width="9" height="7" rx="1.5" />
                      <path d="M5.5 7V5a2 2 0 0 1 4 0v2" />
                    </svg>
                    DeskAI can make mistakes. Check important information.
                  </p>
                </>
              )}
          </main>
          {handoffConversationId && (
            <HumanChatWidget
              conversationId={handoffConversationId}
              embedded
              onClosed={handleHandoffClosed}
            />
          )}
        </div>
      </div>

      <HumanSupportHistoryWidget />

      {showHandoffPopup &&
        handoffConversationId &&
        handoffDisplayId &&
        handoffTicket && (
        <HumanSupportPopup
          displayId={handoffDisplayId}
          ticket={handoffTicket}
          onClose={() => setShowHandoffPopup(false)}
        />
      )}
    </div>
  )
}
