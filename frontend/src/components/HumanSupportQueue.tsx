import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  getHandoffErrorMessage,
  getCachedHumanConversations,
  getHumanConversation,
  getHumanConversations,
} from '../services/handoffService'
import type {
  HumanChatMessage,
  HumanConversationStatus,
  HumanConversationSummary,
} from '../types/handoff'
import { formatServiceRequestId } from '../utils/handoff'
import { HumanConversationChat } from './HumanConversationChat'
import { HumanConversationList } from './HumanConversationList'

interface HumanSupportQueueProps {
  isActive: boolean
}

function areConversationsEqual(
  current: HumanConversationSummary[],
  next: HumanConversationSummary[],
): boolean {
  return (
    current.length === next.length &&
    current.every((conversation, index) => {
      const updated = next[index]
      return (
        conversation.id === updated?.id &&
        conversation.conversation_id === updated.conversation_id &&
        conversation.ticket_id === updated.ticket_id &&
        conversation.status === updated.status &&
        conversation.priority === updated.priority &&
        conversation.category === updated.category &&
        conversation.assigned_agent === updated.assigned_agent &&
        conversation.created_at === updated.created_at &&
        conversation.updated_at === updated.updated_at
      )
    })
  )
}

export const HumanSupportQueue = memo(function HumanSupportQueue({
  isActive,
}: HumanSupportQueueProps) {
  const [conversations, setConversations] = useState<HumanConversationSummary[]>(
    () => getCachedHumanConversations() ?? [],
  )
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [filter, setFilter] = useState<
    'All' | Exclude<HumanConversationStatus, 'Waiting'>
  >('All')
  const [error, setError] = useState<string | null>(null)
  const [lastViewedAt, setLastViewedAt] = useState<Record<string, string>>({})
  const [lastMessagePreview, setLastMessagePreview] = useState<Record<string, string>>({})
  const [mobileChatOpen, setMobileChatOpen] = useState(false)
  const initializedActivity = useRef(false)
  const selectedIdRef = useRef<string | null>(null)
  const previewLoadedIds = useRef(new Set<string>())
  const isMounted = useRef(false)

  useEffect(() => {
    isMounted.current = true
    return () => {
      isMounted.current = false
    }
  }, [])

  const handleMessagesLoaded = useCallback(
    (conversationId: string, messages: HumanChatMessage[]) => {
      const latestMessage = messages[messages.length - 1]?.message
      if (!latestMessage) return
      setLastMessagePreview((current) =>
        current[conversationId] === latestMessage
          ? current
          : { ...current, [conversationId]: latestMessage },
      )
    },
    [],
  )

  useEffect(() => {
    let active = true
    let timeoutId: number | undefined
    let firstPoll = true
    async function poll() {
      try {
        const result = await getHumanConversations(!firstPoll)
        firstPoll = false
        if (!active) return
        setConversations((current) =>
          areConversationsEqual(current, result) ? current : result,
        )
        setError(null)
        const selectedId =
          selectedIdRef.current &&
          result.some(
            (conversation) =>
              conversation.conversation_id === selectedIdRef.current,
          )
            ? selectedIdRef.current
            : result[0]?.conversation_id ?? null
        selectedIdRef.current = selectedId
        setSelectedId(selectedId)
        for (const conversation of result) {
          if (previewLoadedIds.current.has(conversation.conversation_id)) continue
          previewLoadedIds.current.add(conversation.conversation_id)
          if (conversation.conversation_id === selectedId) continue
          void getHumanConversation(conversation.conversation_id)
            .then((detail) => {
              if (isMounted.current) {
                handleMessagesLoaded(conversation.conversation_id, detail.messages)
              }
            })
            .catch((previewError: unknown) => {
              if (!isMounted.current) return
              setLastMessagePreview((current) => ({
                ...current,
                [conversation.conversation_id]: 'Preview unavailable',
              }))
              setError(getHandoffErrorMessage(previewError))
            })
        }
        const firstLoad = !initializedActivity.current
        setLastViewedAt((current) => {
          let next = current
          for (const conversation of result) {
            if (
              firstLoad ||
              conversation.conversation_id === selectedIdRef.current
            ) {
              if (next[conversation.conversation_id] !== conversation.updated_at) {
                if (next === current) next = { ...current }
                next[conversation.conversation_id] = conversation.updated_at
              }
            }
          }
          return next
        })
        initializedActivity.current = true
      } catch (pollError: unknown) {
        if (active) setError(getHandoffErrorMessage(pollError))
      } finally {
        if (active && isActive) {
          timeoutId = window.setTimeout(() => void poll(), 2000)
        }
      }
    }
    void poll()
    return () => {
      active = false
      if (timeoutId !== undefined) window.clearTimeout(timeoutId)
    }
  }, [handleMessagesLoaded, isActive])

  function handleSelect(conversationId: string) {
    selectedIdRef.current = conversationId
    setSelectedId(conversationId)
    setMobileChatOpen(true)
    const selected = conversations.find(
      (conversation) => conversation.conversation_id === conversationId,
    )
    if (selected) {
      setLastViewedAt((current) =>
        current[conversationId] === selected.updated_at
          ? current
          : { ...current, [conversationId]: selected.updated_at },
      )
    }
  }

  function handleUpdated() {
    void getHumanConversations(true)
      .then((result) =>
        setConversations((current) =>
          areConversationsEqual(current, result) ? current : result,
        ),
      )
      .catch((updateError: unknown) => setError(getHandoffErrorMessage(updateError)))
  }

  const counts = useMemo(() => ({
    pending: conversations.filter(
      (conversation) =>
        conversation.status === 'Pending' || conversation.status === 'Waiting',
    ).length,
    assigned: conversations.filter((conversation) => conversation.status === 'Assigned').length,
    active: conversations.filter((conversation) => conversation.status === 'In Progress').length,
    resolved: conversations.filter((conversation) => conversation.status === 'Resolved').length,
    closed: conversations.filter((conversation) => conversation.status === 'Closed').length,
  }), [conversations])
  const displayIdByConversationId = useMemo(
    () =>
      new Map(
        conversations.map((conversation) => [
          conversation.conversation_id,
          formatServiceRequestId(conversation.id),
        ]),
      ),
    [conversations],
  )
  const unreadIds = useMemo(
    () =>
      new Set(
        conversations
          .filter((conversation) => {
            const viewedAt = lastViewedAt[conversation.conversation_id]
            return (
              !viewedAt ||
              Date.parse(conversation.updated_at) > Date.parse(viewedAt)
            )
          })
          .map((conversation) => conversation.conversation_id),
      ),
    [conversations, lastViewedAt],
  )

  return (
    <section
      className="human-support-queue"
      aria-labelledby="human-support-title"
      hidden={!isActive}
    >
      <header className="human-support-queue__header">
        <div>
          <p className="ticket-eyebrow">SERVICE OPERATIONS</p>
          <h2 id="human-support-title">Human support</h2>
        </div>
        <div className="human-queue-summary" aria-label="Human support metrics">
          <span><span>Pending</span><strong>{counts.pending}</strong></span>
          <span><span>Assigned</span><strong>{counts.assigned}</strong></span>
          <span><span>Active</span><strong>{counts.active}</strong></span>
          <span><span>Resolved</span><strong>{counts.resolved}</strong></span>
          <span><span>Closed</span><strong>{counts.closed}</strong></span>
          <span className="human-queue-refresh"><i /> Live · 2s</span>
        </div>
      </header>
      {error && <p className="human-admin-error" role="alert">{error}</p>}
      <div className={`human-support-queue__workspace${mobileChatOpen ? ' human-support-queue__workspace--chat-open' : ''}`}>
        <HumanConversationList
          conversations={conversations}
          selectedId={selectedId}
          displayIdByConversationId={displayIdByConversationId}
          unreadIds={unreadIds}
          lastMessagePreview={lastMessagePreview}
          filter={filter}
          onFilterChange={setFilter}
          onSelect={handleSelect}
          mobileChatOpen={mobileChatOpen}
        />
        <HumanConversationChat
          conversationId={selectedId}
          displayId={selectedId ? displayIdByConversationId.get(selectedId) ?? '' : ''}
          onMessagesLoaded={handleMessagesLoaded}
          onUpdated={handleUpdated}
          isActive={isActive}
          mobileChatOpen={mobileChatOpen}
          onMobileBack={() => setMobileChatOpen(false)}
        />
      </div>
    </section>
  )
})
