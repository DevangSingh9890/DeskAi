import type { ChatMessage } from '../types/chat'
import { AssistantResponseView } from './AssistantResponseView'
import { SatisfactionWidget } from './SatisfactionWidget'
import { TicketRecommendationCard } from './TicketRecommendationCard'
import { TicketCreatedCard } from './TicketCreatedCard'
import { TransferToHumanCard } from './TransferToHumanCard'

interface MessageBubbleProps {
  message: ChatMessage
  onTicketDecision: (messageId: string, approved: boolean) => void
  onAnswerFeedback: (messageId: string, helpful: boolean) => void
  onHandoff: (messageId: string) => void
  onContinueWithAI: (messageId: string) => void
  handoffPending: boolean
  handoffError: string | null
  handoffExists: boolean
}

function AssistantMark() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 2.8 13.8 9l6.2 1.8-6.2 1.8-1.8 6.2-1.8-6.2L4 10.8 10.2 9 12 2.8Z" />
      <path d="m19 15 .9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9L19 15Z" />
    </svg>
  )
}

export function MessageBubble({
  message,
  onTicketDecision,
  onAnswerFeedback,
  onHandoff,
  onContinueWithAI,
  handoffPending,
  handoffError,
  handoffExists,
}: MessageBubbleProps) {
  const isAssistant = message.role === 'assistant'
  const showTransferCard =
    isAssistant &&
    message.handoffRecommended &&
    !message.handoffDismissed &&
    !handoffExists

  return (
    <article
      className={`message-row ${isAssistant ? 'message-row--assistant' : 'message-row--user'}`}
    >
      {isAssistant && (
        <div className="message-avatar message-avatar--assistant">
          <AssistantMark />
        </div>
      )}
      <div className="message-content">
        <div className="message-meta">
          <span className="message-author">
            {isAssistant ? 'DeskAI Assistant' : 'You'}
          </span>
          <time
            className="message-time"
            dateTime={message.timestamp.toISOString()}
            title={message.timestamp.toLocaleString()}
          >
            {message.timestamp.toLocaleTimeString([], {
              hour: 'numeric',
              minute: '2-digit',
            })}
          </time>
        </div>
        {isAssistant && message.agentResponse ? (
          <AssistantResponseView
            content={message.content}
            response={message.agentResponse}
          />
        ) : (
          <div className={`message-bubble ${isAssistant ? 'message-bubble--assistant' : 'message-bubble--user'}`}>
            {message.content}
          </div>
        )}
        {isAssistant &&
          message.agentResponse &&
          !message.handoffRecommended &&
          !message.satisfaction && (
            <SatisfactionWidget
              onFeedback={(helpful) => onAnswerFeedback(message.id, helpful)}
            />
          )}
        {isAssistant && message.agentResponse && !message.handoffRecommended && (
          <TicketRecommendationCard
            recommendation={message.agentResponse.ticket_recommendation}
            status={message.agentResponse.ticket_status}
            approvalState={message.ticketApprovalState}
            approvalError={message.ticketApprovalError}
            createdTicket={message.createdTicket}
            onApprove={() => onTicketDecision(message.id, true)}
            onReject={() => onTicketDecision(message.id, false)}
          />
        )}
        {isAssistant && message.handoffRecommended && message.createdTicket && (
          <TicketCreatedCard ticket={message.createdTicket} />
        )}
        {showTransferCard && (
          <TransferToHumanCard
            disabled={handoffPending}
            error={handoffError}
            onTransfer={() => onHandoff(message.id)}
            onContinue={() => onContinueWithAI(message.id)}
          />
        )}
      </div>
      {!isAssistant && (
        <div className="message-avatar message-avatar--user" aria-hidden="true">
          Y
        </div>
      )}
    </article>
  )
}
