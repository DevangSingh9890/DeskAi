import { memo, useEffect, useState } from 'react'
import {
  deleteHistoricalResolution,
  getHistoricalResolution,
  getHistoricalResolutionAnalytics,
  getHistoricalResolutions,
  type HistoricalResolutionAnalytics,
  type HistoricalResolutionRecord,
} from '../services/historicalResolutionService'

interface HistoricalResolutionsPageProps {
  isActive: boolean
}

function formatDate(value: string | null): string {
  if (!value) return 'Not provided'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Not provided' : date.toLocaleString()
}

function formatResolutionDate(value: string | null): string {
  if (!value) return 'Not provided'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Not provided'
  return date.toLocaleDateString('en-GB', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  })
}

interface ConversationEntry {
  speaker: 'DeskAI' | 'User' | 'Human Agent'
  message: string
}

function parseConversation(summary: string): ConversationEntry[] {
  const entries: ConversationEntry[] = []
  const pattern = /(User|DeskAI|Human Agent):\s*([\s\S]*?)(?=(?:User|DeskAI|Human Agent):|$)/gi
  let match: RegExpExecArray | null
  while ((match = pattern.exec(summary)) !== null) {
    const speaker = match[1] as ConversationEntry['speaker']
    const message = match[2].replace(/^\s+|\s+$/g, '')
    if (message) entries.push({ speaker, message })
  }

  if (entries.length) return entries
  const fallback = summary.trim()
  return fallback
    ? [{ speaker: 'Human Agent', message: fallback }]
    : []
}

function resolutionActions(resolution: string): string[] {
  const lines = resolution
    .split(/\n/)
    .map((line) => line.replace(/^(?:[-*•]|\d+[.)])\s*/, '').trim())
    .filter(Boolean)
  if (lines.length > 1) return lines
  return resolution
    .split(/(?<=\.)\s+/)
    .map((line) => line.trim())
    .filter(Boolean)
}

export const HistoricalResolutionsPage = memo(function HistoricalResolutionsPage({
  isActive,
}: HistoricalResolutionsPageProps) {
  const [items, setItems] = useState<HistoricalResolutionRecord[]>([])
  const [analytics, setAnalytics] =
    useState<HistoricalResolutionAnalytics | null>(null)
  const [selected, setSelected] =
    useState<HistoricalResolutionRecord | null>(null)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [page, setPage] = useState(1)
  const [totalPages, setTotalPages] = useState(1)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isActive) return
    let active = true
    setLoading(true)
    Promise.all([
      getHistoricalResolutions(query, category, page, 10),
      getHistoricalResolutionAnalytics(),
    ])
      .then(([list, metrics]) => {
        if (!active) return
        setItems(list.items)
        setTotal(list.total)
        setTotalPages(list.total_pages)
        setAnalytics(metrics)
        setError(null)
      })
      .catch(() => {
        if (active) setError('Historical resolutions are unavailable.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [isActive, query, category, page])

  async function openDetails(ticketId: string) {
    try {
      setSelected(await getHistoricalResolution(ticketId))
    } catch {
      setError('Historical resolution details are unavailable.')
    }
  }

  async function removeResolution(ticketId: string) {
    if (!window.confirm(`Remove historical resolution ${ticketId}?`)) return
    try {
      await deleteHistoricalResolution(ticketId)
      setSelected(null)
      setPage(1)
      setItems((current) =>
        current.filter((item) => item.ticket_id !== ticketId),
      )
    } catch {
      setError('The historical resolution could not be removed.')
    }
  }

  if (!isActive) return null

  return (
    <section className="historical-admin-page" aria-label="Historical resolutions">
      <header className="historical-admin-header">
        <div>
          <p className="ticket-eyebrow">KNOWLEDGE MANAGEMENT</p>
          <h2>Historical Resolutions</h2>
          <p>Inspect and manage resolutions learned from resolved incidents.</p>
        </div>
        <span className="historical-admin-health">Learning active</span>
      </header>

      <div className="historical-admin-metrics">
        <article>
          <span>Historical resolutions learned</span>
          <strong>{analytics?.total_historical_resolutions ?? total}</strong>
          <small>Verified knowledge records</small>
        </article>
        <article>
          <span>Successful retrievals</span>
          <strong>{analytics?.total_retrievals ?? 0}</strong>
          <small>Historical matches reused</small>
        </article>
        <article>
          <span>Average confidence</span>
          <strong>
            {analytics
              ? `${Math.round(analytics.average_confidence * 100)}%`
              : '0%'}
          </strong>
          <small>Across retrieved resolutions</small>
        </article>
        <article>
          <span>Most reused resolution</span>
          <strong className="historical-admin-metric-ticket">
            {analytics?.most_reused_resolution?.ticket_id ?? 'No usage yet'}
          </strong>
          <small>
            {analytics?.most_reused_resolution
              ? `${analytics.most_reused_resolution.usage_count} uses`
              : 'Waiting for retrieval'}
          </small>
        </article>
        <article>
          <span>Successful retrieval rate</span>
          <strong>
            {analytics?.resolution_success_rate !== null &&
            analytics?.resolution_success_rate !== undefined
              ? `${Math.round(analytics.resolution_success_rate * 100)}%`
              : 'No data'}
          </strong>
          <small>Verified resolution outcomes</small>
        </article>
        <article>
          <span>Knowledge growth</span>
          <strong>{total > 0 ? 'Growing' : 'Starting'}</strong>
          <small>{total} active records</small>
        </article>
      </div>

      <div className="historical-admin-toolbar">
        <label>
          <span>Search</span>
          <input
            value={query}
            onChange={(event) => {
              setQuery(event.target.value)
              setPage(1)
            }}
            placeholder="Ticket, issue, or resolution"
          />
        </label>
        <label>
          <span>Category</span>
          <input
            value={category}
            onChange={(event) => {
              setCategory(event.target.value)
              setPage(1)
            }}
            placeholder="All categories"
          />
        </label>
      </div>

      {error && <p className="historical-admin-error" role="alert">{error}</p>}
      {loading ? (
        <p className="historical-admin-loading">Loading historical resolutions...</p>
      ) : (
        <>
          {items.length ? (
            <div className="historical-admin-card-grid">
              {items.map((item) => (
                <article
                  className="historical-resolution-knowledge-card"
                  key={item.ticket_id}
                >
                  <header className="historical-resolution-knowledge-card__header">
                    <div>
                      <p>HISTORICAL INCIDENT</p>
                      <h3>{item.ticket_number}</h3>
                    </div>
                    <span className="historical-admin-status">
                      <i /> Learned
                    </span>
                  </header>
                  <div className="historical-resolution-knowledge-card__body">
                    <section>
                      <span className="historical-admin-field-label">Issue</span>
                      <p>{item.issue_summary}</p>
                    </section>
                    <div className="historical-resolution-knowledge-card__metadata">
                      <div>
                        <span className="historical-admin-field-label">Category</span>
                        <strong>{item.category}</strong>
                      </div>
                      <div>
                        <span className="historical-admin-field-label">Confidence</span>
                        <strong>
                          {item.average_confidence
                            ? `${Math.round(item.average_confidence * 100)}%`
                            : 'No usage'}
                        </strong>
                      </div>
                      <div>
                        <span className="historical-admin-field-label">Used</span>
                        <strong>{item.usage_count} times</strong>
                      </div>
                    </div>
                    {item.resolution && (
                      <section className="historical-resolution-verified-card">
                        <span>✓ VERIFIED RESOLUTION</span>
                        <div className="historical-admin-card-resolution-fields">
                          <p><strong>Root Cause:</strong> {item.root_cause}</p>
                          <p><strong>Resolution:</strong> {item.resolution}</p>
                          <p><strong>Outcome:</strong> {item.outcome}</p>
                        </div>
                      </section>
                    )}
                  </div>
                  <footer>
                    <span>{formatResolutionDate(item.resolution_date)}</span>
                    <button
                      type="button"
                      onClick={() => void openDetails(item.ticket_id)}
                    >
                      View Details
                      <span aria-hidden="true">→</span>
                    </button>
                  </footer>
                </article>
              ))}
            </div>
          ) : (
            <div className="historical-admin-empty">
              <span aria-hidden="true">◇</span>
              <h3>No historical resolutions learned yet</h3>
              <p>Resolved Human Support incidents will appear here after indexing.</p>
            </div>
          )}
        </>
      )}

      {totalPages > 1 && (
        <div className="historical-admin-pagination">
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => setPage((current) => Math.max(1, current - 1))}
          >
            Previous
          </button>
          <span>Page {page} of {totalPages}</span>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => setPage((current) => current + 1)}
          >
            Next
          </button>
        </div>
      )}

      {selected && (
        <div className="historical-admin-drawer-shell">
          <button
            className="historical-admin-drawer-backdrop"
            type="button"
            aria-label="Close historical resolution details"
            onClick={() => setSelected(null)}
          />
          <aside
            className="historical-admin-drawer"
            aria-label={`Historical resolution ${selected.ticket_number}`}
          >
            <header className="historical-admin-drawer__hero">
              <div className="historical-admin-drawer__title">
                <span aria-hidden="true">✓</span>
                <div>
                  <p>HISTORICAL RESOLUTION LEARNED</p>
                  <h3>{selected.ticket_number}</h3>
                </div>
              </div>
              <button
                type="button"
                aria-label="Close details"
                onClick={() => setSelected(null)}
              >
                ×
              </button>
            </header>
            <div className="historical-admin-drawer__summary">
              <div>
                <span>Category</span>
                <strong>{selected.category}</strong>
              </div>
              <div>
                <span>Similarity usage</span>
                <strong>{selected.usage_count}</strong>
              </div>
              <div>
                <span>Confidence</span>
                <strong>
                  {selected.average_confidence
                    ? `${Math.round(selected.average_confidence * 100)}%`
                    : 'No usage'}
                </strong>
              </div>
              <div>
                <span>Resolution date</span>
                <strong>{formatResolutionDate(selected.resolution_date)}</strong>
              </div>
            </div>
            <div className="historical-admin-drawer__body">
              <section className="historical-admin-detail-section">
                <h4>Issue</h4>
                <p>{selected.issue_summary}</p>
              </section>
              <section className="historical-admin-detail-section">
                <h4>Root Cause</h4>
                <p>{selected.root_cause}</p>
              </section>
              <section className="historical-admin-verified-resolution">
                <div>
                  <span aria-hidden="true">✓</span>
                  <div>
                    <p>VERIFIED RESOLUTION</p>
                    <h4>{selected.outcome}</h4>
                  </div>
                </div>
                <p className="historical-admin-resolution-action">
                  <strong>Root Cause:</strong> {selected.root_cause}
                </p>
                {resolutionActions(selected.resolution).map((action, index) => (
                  <p className="historical-admin-resolution-action" key={`${action}-${index}`}>
                    <span aria-hidden="true">✓</span>
                    <strong>Resolution:</strong>&nbsp;{action}
                  </p>
                ))}
              </section>
              <section className="historical-admin-conversation">
                <div className="historical-admin-section-heading">
                  <h4>Human Conversation</h4>
                  <span>{parseConversation(selected.conversation_summary).length} exchanges</span>
                </div>
                <div className="historical-admin-conversation-timeline">
                  {parseConversation(selected.conversation_summary).map((entry, index) => (
                    <article
                      className={`historical-admin-conversation-entry historical-admin-conversation-entry--${entry.speaker.toLowerCase().replace(' ', '-')}`}
                      key={`${entry.speaker}-${index}`}
                    >
                      <span className="historical-admin-speaker-badge">
                        {entry.speaker === 'DeskAI'
                          ? 'AI'
                          : entry.speaker === 'Human Agent'
                            ? 'SE'
                            : 'U'}
                      </span>
                      <div>
                        <strong>{entry.speaker}</strong>
                        <p>{entry.message}</p>
                      </div>
                    </article>
                  ))}
                  {parseConversation(selected.conversation_summary).length === 0 && (
                    <p className="historical-admin-empty-conversation">
                      No Human Support conversation was recorded.
                    </p>
                  )}
                </div>
              </section>
              <section className="historical-admin-detail-section historical-admin-sources">
                <h4>Sources</h4>
                <div className="historical-admin-chips">
                  {selected.sources.length
                    ? selected.sources.map((source) => (
                        <span key={source}>{source}</span>
                      ))
                    : <span>No external source recorded</span>}
                </div>
              </section>
              <section className="historical-admin-detail-grid">
                <div>
                  <h4>Embedding</h4>
                  <dl>
                    <div><dt>Status</dt><dd>{selected.embedding_status}</dd></div>
                    <div><dt>Model</dt><dd>{selected.embedding_model}</dd></div>
                    <div><dt>Dimensions</dt><dd>{selected.embedding_dimensions}</dd></div>
                  </dl>
                </div>
                <div>
                  <h4>Retrieval Analytics</h4>
                  <dl>
                    <div><dt>Used</dt><dd>{selected.usage_count} times</dd></div>
                    <div>
                      <dt>Average confidence</dt>
                      <dd>
                        {selected.average_confidence
                          ? `${Math.round(selected.average_confidence * 100)}%`
                          : 'No usage'}
                      </dd>
                    </div>
                    <div><dt>Last retrieved</dt><dd>{formatDate(selected.last_retrieved_at)}</dd></div>
                  </dl>
                </div>
              </section>
              <section className="historical-admin-detail-section">
                <h4>Retrieval History</h4>
                {selected.retrieval_history.length ? (
                  <ol className="historical-admin-retrieval-history">
                    {selected.retrieval_history.slice().reverse().map((entry, index) => (
                      <li key={`${entry.retrieved_at}-${index}`}>
                        <span>{formatDate(entry.retrieved_at)}</span>
                        <strong>{Math.round(entry.confidence * 100)}%</strong>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p>No retrieval history yet.</p>
                )}
              </section>
            </div>
            <footer>
              <button
                type="button"
                className="historical-admin-delete"
                onClick={() => void removeResolution(selected.ticket_id)}
              >
                Remove from learning
              </button>
            </footer>
          </aside>
        </div>
      )}
    </section>
  )
})
