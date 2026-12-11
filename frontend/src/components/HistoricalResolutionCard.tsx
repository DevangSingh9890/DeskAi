import type { SimilarTicket } from '../types/ticket'

export interface HistoricalIncidentNotice {
  issue: string
  resolution: string
}

interface SimilarTicketDetails extends SimilarTicket {
  score?: number | null
  similarity_score?: number | null
  resolved_at?: string | null
  resolution_date?: string | null
}

interface HistoricalResolutionCardProps {
  tickets?: SimilarTicketDetails[] | null
  notices?: HistoricalIncidentNotice[]
}

function formatResolutionDate(value: string | null | undefined): string {
  if (!value) return 'Not provided'
  const date = new Date(value)
  return Number.isNaN(date.getTime())
    ? 'Not provided'
    : date.toLocaleDateString()
}

function resolutionScore(ticket: SimilarTicketDetails): number | undefined {
  const score = ticket.score ?? ticket.similarity_score
  return typeof score === 'number' && Number.isFinite(score)
    ? Math.max(0, Math.min(1, score))
    : undefined
}

function resolutionPreview(value: string): string {
  const normalized = value.trim()
  return normalized.length > 240
    ? `${normalized.slice(0, 237).trimEnd()}...`
    : normalized
}

function normalizeIssue(value: string): string {
  return value.trim().toLocaleLowerCase().replace(/\s+/g, ' ')
}

export function HistoricalResolutionCard({
  tickets,
  notices = [],
}: HistoricalResolutionCardProps) {
  const incidents = notices.length
    ? notices.map((notice, index) => {
        const matchingTicket = tickets?.find(
          (ticket) => normalizeIssue(ticket.summary) === normalizeIssue(notice.issue),
        )
        return {
          key: matchingTicket?.ticket_id ?? `${notice.issue}-${index}`,
          ticketId: matchingTicket?.ticket_id ?? null,
          ticketNumber: matchingTicket?.ticket_number ?? null,
          issue: notice.issue,
          resolution: notice.resolution,
          category: matchingTicket?.category ?? null,
          score: matchingTicket ? resolutionScore(matchingTicket) : undefined,
          confidence: matchingTicket?.confidence,
          confidenceLabel: matchingTicket?.confidence_label,
          resolvedAt: formatResolutionDate(
            matchingTicket?.resolved_at ?? matchingTicket?.resolution_date,
          ),
          matchReasons: matchingTicket?.match_reasons ?? [],
        }
      })
    : (tickets ?? []).map((ticket) => ({
        key: ticket.ticket_id,
        ticketId: ticket.ticket_id,
        ticketNumber: ticket.ticket_number,
        issue: ticket.summary,
        resolution: ticket.resolution ?? '',
        category: ticket.category,
        score: resolutionScore(ticket),
        confidence: ticket.confidence,
        confidenceLabel: ticket.confidence_label,
        resolvedAt: formatResolutionDate(
          ticket.resolved_at ?? ticket.resolution_date,
        ),
        matchReasons: ticket.match_reasons ?? [],
      }))

  if (incidents.length === 0) return null

  return (
    <section
      className="historical-resolution-card"
      aria-label="Similar historical incidents"
    >
      <header className="historical-resolution-card__header">
        <span className="historical-resolution-card__icon" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M12 3.5a8.5 8.5 0 0 0-7.3 12.85L4 20l3.75-.7A8.5 8.5 0 1 0 12 3.5Z" />
            <path d="M8.5 10.5h7M8.5 14h4.5" />
          </svg>
        </span>
        <div>
          <p className="historical-resolution-card__eyebrow">DESKAI MEMORY</p>
          <h3>Similar Historical Resolution Found</h3>
        </div>
        <span className="historical-resolution-card__badge">
          Historical Resolution
        </span>
      </header>
      <p className="historical-resolution-card__intro">
        A related issue was resolved before. Review what worked alongside
        DeskAI&apos;s recommendation.
      </p>
      <div className="historical-resolution-list">
        {incidents.map((incident) => (
          <article className="historical-resolution-item" key={incident.key}>
            <div className="historical-resolution-item__topline">
              <span className="historical-resolution-item__ticket">
                {incident.ticketNumber ?? incident.ticketId ?? 'Historical case'}
              </span>
              {incident.score !== undefined && (
                <span className="historical-resolution-item__score">
                  {Math.round((incident.confidence ?? incident.score ?? 0) * 100)}%
                  {incident.confidenceLabel
                    ? ` ${incident.confidenceLabel} confidence`
                    : ' confidence'}
                </span>
              )}
            </div>
            <div className="historical-resolution-item__preview">
              <h4>Previous issue</h4>
              <p>{incident.issue || 'Issue summary not provided.'}</p>
            </div>
            <div className="historical-resolution-item__preview historical-resolution-item__preview--resolution">
              <h4>Previous resolution</h4>
              <p>
                {incident.resolution
                  ? resolutionPreview(incident.resolution)
                  : 'Resolution details are not available.'}
              </p>
            </div>
            {incident.matchReasons.length > 0 && (
              <div className="historical-resolution-item__why">
                <h4>Why it matched</h4>
                <p>{incident.matchReasons.join(' · ')}</p>
              </div>
            )}
            <details className="historical-resolution-item__details">
              <summary>View Historical Resolution</summary>
              <dl>
                <div>
                  <dt>Issue</dt>
                  <dd>{incident.issue || 'Not provided'}</dd>
                </div>
                <div>
                  <dt>Resolution</dt>
                  <dd>{incident.resolution || 'Not provided'}</dd>
                </div>
                <div>
                  <dt>Ticket ID</dt>
                  <dd>{incident.ticketId ?? 'Not provided by this response'}</dd>
                </div>
                <div>
                  <dt>Resolution date</dt>
                  <dd>{incident.resolvedAt}</dd>
                </div>
                <div>
                  <dt>Category</dt>
                  <dd>{incident.category ?? 'Not provided'}</dd>
                </div>
              </dl>
            </details>
          </article>
        ))}
      </div>
    </section>
  )
}
