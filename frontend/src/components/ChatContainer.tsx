import { useEffect, useRef } from 'react'
import type { ChatMessage } from '../types/chat'
import { MessageBubble } from './MessageBubble'

interface ChatContainerProps {
  messages: ChatMessage[]
  historyMode?: boolean
  isLoading: boolean
  error: string | null
  onSelectSuggestion: (value: string) => void
  onTicketDecision: (messageId: string, approved: boolean) => void
  onAnswerFeedback: (messageId: string, helpful: boolean) => void
  onHandoff: (messageId: string) => void
  onContinueWithAI: (messageId: string) => void
  handoffPending: boolean
  handoffError: string | null
  handoffExists: boolean
}

const suggestions = [
  'I can’t connect to the VPN',
  'Help me reset my password',
  'My laptop is running slowly',
]

function ThinkingIndicator() {
  return (
    <div className="message-row message-row--assistant">
      <div className="message-avatar message-avatar--assistant" aria-hidden="true">
        <svg viewBox="0 0 24 24">
          <path d="M12 2.8 13.8 9l6.2 1.8-6.2 1.8-1.8 6.2-1.8-6.2L4 10.8 10.2 9 12 2.8Z" />
        </svg>
      </div>
      <div className="message-content message-content--agent">
        <div className="message-meta">
          <span className="message-author">DeskAI Assistant</span>
        </div>
        <div
          className="message-bubble message-bubble--assistant thinking-indicator"
          role="status"
          aria-live="polite"
        >
          <span>DeskAI is thinking...</span>
          <span className="thinking-indicator__dots" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
        </div>
      </div>
    </div>
  )
}

export function ChatContainer({
  messages,
  historyMode = false,
  isLoading,
  error,
  onSelectSuggestion,
  onTicketDecision,
  onAnswerFeedback,
  onHandoff,
  onContinueWithAI,
  handoffPending,
  handoffError,
  handoffExists,
}: ChatContainerProps) {
  const messageListRef = useRef<HTMLDivElement>(null)
  const shouldAutoScrollRef = useRef(true)
  const latestMessageId = messages[messages.length - 1]?.id
  const previousScrollStateRef = useRef({ latestMessageId, isLoading })

  useEffect(() => {
    const messageList = messageListRef.current
    const shouldScrollForUpdate =
      previousScrollStateRef.current.latestMessageId !== latestMessageId ||
      previousScrollStateRef.current.isLoading !== isLoading
    previousScrollStateRef.current = { latestMessageId, isLoading }
    if (shouldScrollForUpdate && shouldAutoScrollRef.current && messageList) {
      messageList.scrollTo({ top: messageList.scrollHeight, behavior: 'smooth' })
    }
  }, [latestMessageId, isLoading])

  function handleMessageListScroll() {
    const messageList = messageListRef.current
    if (!messageList) return
    shouldAutoScrollRef.current =
      messageList.scrollHeight - messageList.scrollTop - messageList.clientHeight < 80
  }

  return (
    <section className="chat-container" aria-label="AI assistant conversation">
      <div className="conversation-toolbar">
        <div className="conversation-title">
          <span className="conversation-avatar" aria-hidden="true">
            <svg viewBox="0 0 24 24">
              <path d="M12 2.8 13.8 9l6.2 1.8-6.2 1.8-1.8 6.2-1.8-6.2L4 10.8 10.2 9 12 2.8Z" />
              <path d="m19 15 .9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9L19 15Z" />
            </svg>
          </span>
          <div>
            <h2>{historyMode ? 'AI Conversation History' : 'DeskAI Assistant'}</h2>
            <p>
              <span className="status-dot" />
              {historyMode ? 'Transferred to Human Support' : 'Ready to help'}
            </p>
          </div>
        </div>
        <span className="conversation-secure">
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <rect x="3.5" y="7" width="9" height="7" rx="1.5" />
            <path d="M5.5 7V5a2 2 0 0 1 4 0v2" />
          </svg>
          Private conversation
        </span>
      </div>

      <div
        className="message-list"
        ref={messageListRef}
        onScroll={handleMessageListScroll}
        aria-label="Conversation messages"
        aria-live="polite"
        aria-relevant="additions"
      >
        {messages.map((message) => (
          <MessageBubble
            key={message.id}
            message={message}
            onTicketDecision={onTicketDecision}
            onAnswerFeedback={onAnswerFeedback}
            onHandoff={onHandoff}
            onContinueWithAI={onContinueWithAI}
            handoffPending={handoffPending}
            handoffError={handoffError}
            handoffExists={handoffExists}
          />
        ))}

        {messages.length === 1 && !isLoading && (
          <div className="suggestions" aria-label="Suggested questions">
            <p>Try asking about</p>
            <div className="suggestion-list">
              {suggestions.map((suggestion) => (
                <button
                  className="suggestion-chip"
                  key={suggestion}
                  type="button"
                  onClick={() => onSelectSuggestion(suggestion)}
                >
                  {suggestion}
                  <span aria-hidden="true">↗</span>
                </button>
              ))}
            </div>
          </div>
        )}

        {isLoading && (
          <ThinkingIndicator />
        )}
      </div>

      {error && (
        <div className="error-message" role="alert">
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <circle cx="10" cy="10" r="7" />
            <path d="M10 6.5v4M10 13.5h.01" />
          </svg>
          <span>{error}</span>
        </div>
      )}
    </section>
  )
}
