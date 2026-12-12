import type { AgentChatResponse } from '../types/chat'
import type { KnowledgeCitation } from '../types/chat'
import type { SimilarTicket } from '../types/ticket'
import { api } from '../services/api'
import {
  HistoricalResolutionCard,
  type HistoricalIncidentNotice,
} from './HistoricalResolutionCard'

interface AssistantResponseViewProps {
  content: string
  response?: AgentChatResponse | null
}

interface ParsedHistoricalNotice {
  incidents: HistoricalIncidentNotice[]
  recommendation: string
}

function parseHistoricalNotice(content: string): ParsedHistoricalNotice | null {
  const marker = 'Similar historical incident found.'
  const trimmedContent = content.trimStart()
  if (!trimmedContent.startsWith(marker)) return null

  const body = trimmedContent.slice(marker.length).trimStart()
  const nextSection = body.search(
    /\n(?:Likely cause:|Troubleshooting steps:|Escalation recommendation:|Sources:)/i,
  )
  const noticeText = nextSection === -1 ? body : body.slice(0, nextSection)
  const recommendation =
    nextSection === -1 ? '' : body.slice(nextSection).trim()
  const incidents = noticeText
    .split(/(?=Previous issue:\s*)/)
    .map((block) => {
      const issue = block.match(/^Previous issue:\s*(.*)$/m)?.[1]?.trim()
      const resolutionStart = block.indexOf('Resolution summary:')
      if (!issue || resolutionStart === -1) return null
      return {
        issue,
        resolution: block
          .slice(resolutionStart + 'Resolution summary:'.length)
          .trim(),
      }
    })
    .filter((incident): incident is HistoricalIncidentNotice => incident !== null)

  return incidents.length ? { incidents, recommendation } : null
}

function hasTroubleshooting(response: AgentChatResponse | null | undefined): boolean {
  const troubleshooting = response?.troubleshooting
  return Boolean(
    troubleshooting?.likely_cause?.trim() ||
      troubleshooting?.troubleshooting_steps?.some((step) => step.trim()) ||
      troubleshooting?.escalation_recommendation?.trim() ||
      troubleshooting?.recommended_action?.trim(),
  )
}

export function AssistantResponseView({
  content,
  response,
}: AssistantResponseViewProps) {
  const historical = parseHistoricalNotice(content)
  const similarTickets: SimilarTicket[] = response?.similar_tickets ?? []
  const troubleshooting = response?.troubleshooting
  const sources = response?.knowledge_sources?.filter((source) => source.trim()) ?? []
  const citations: KnowledgeCitation[] = (
    response?.knowledge_citations?.filter(
      (citation) => citation.document_id && citation.filename,
    ) ?? []
  )
  if (!citations.length) {
    const derived = new Map<string, KnowledgeCitation>()
    response?.knowledge_results?.forEach((result) => {
      const documentId = result.metadata?.document_id
      const filename = result.metadata?.filename
      if (documentId && filename && !derived.has(documentId)) {
        derived.set(documentId, {
          document_id: documentId,
          filename,
          page: result.metadata?.page,
        })
      }
    })
    citations.push(...derived.values())
  }

  async function openCitation(citation: KnowledgeCitation) {
    try {
      const baseUrl = api.defaults.baseURL ?? window.location.origin
      const documentUrl =
        `${baseUrl.replace(/\/$/, '')}/api/documents/` +
        `${encodeURIComponent(citation.document_id)}/file`
      const { data } = await api.get<Blob>(documentUrl, {
        responseType: 'blob',
      })
      const objectUrl = URL.createObjectURL(data)
      const pageFragment =
        typeof citation.page === 'number' ||
        (typeof citation.page === 'string' && /^\d+$/.test(citation.page))
          ? `#page=${citation.page}`
          : ''
      const opened = window.open(
        `${objectUrl}${pageFragment}`,
        '_blank',
        'noopener,noreferrer',
      )
      if (!opened) {
        URL.revokeObjectURL(objectUrl)
        window.alert('Please allow pop-ups to open this document.')
      } else {
        window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000)
      }
    } catch {
      window.alert('This document is no longer available.')
    }
  }
  const hasStructuredTroubleshooting = hasTroubleshooting(response)
  const recommendationText = historical?.recommendation ?? content

  return (
    <div className="assistant-response">
      <HistoricalResolutionCard
        tickets={similarTickets}
        notices={historical?.incidents}
      />
      {response?.ticket_recommendation?.action === 'find_similar_incidents' &&
        similarTickets.length === 0 &&
        (response.historical_resolutions?.length ?? 0) === 0 && (
          <section className="historical-resolution-no-match" role="status">
            <span aria-hidden="true">◇</span>
            <div>
              <strong>No sufficiently similar historical resolution found</strong>
              <p>DeskAI did not find a confident match in historical incidents.</p>
            </div>
          </section>
        )}
      {hasStructuredTroubleshooting ? (
        <section className="assistant-recommendation">
          <header className="assistant-recommendation__header">
            <span className="assistant-recommendation__spark" aria-hidden="true">
              ✦
            </span>
            <h3>DeskAI Recommendation</h3>
          </header>
          {troubleshooting?.likely_cause?.trim() && (
            <section className="assistant-response-section">
              <h4>Probable Cause</h4>
              <p>{troubleshooting.likely_cause}</p>
            </section>
          )}
          {troubleshooting?.recommended_action?.trim() && (
            <section className="assistant-response-section">
              <h4>Recommended Fix</h4>
              <p>{troubleshooting.recommended_action}</p>
            </section>
          )}
          {troubleshooting?.troubleshooting_steps?.some((step) => step.trim()) && (
            <section className="assistant-response-section">
              <h4>Recommended Steps</h4>
              <ol>
                {troubleshooting.troubleshooting_steps
                  .filter((step) => step.trim())
                  .map((step, index) => (
                    <li key={`${index}-${step}`}>{step}</li>
                  ))}
              </ol>
            </section>
          )}
          {troubleshooting?.escalation_recommendation?.trim() && (
            <section className="assistant-response-section assistant-response-section--escalation">
              <h4>Escalation Recommendation</h4>
              <p>{troubleshooting.escalation_recommendation}</p>
            </section>
          )}
        </section>
      ) : (
        recommendationText.trim() && (
          <section className="assistant-recommendation assistant-recommendation--plain">
            <header className="assistant-recommendation__header">
              <span className="assistant-recommendation__spark" aria-hidden="true">
                ✦
              </span>
              <h3>DeskAI Recommendation</h3>
            </header>
            <p>{recommendationText}</p>
          </section>
        )
      )}
      {(sources.length > 0 || historical?.incidents.length) && (
        <section className="assistant-references" aria-label="Response references">
          <h4>References</h4>
          <div className="assistant-references__items">
            {sources.map((source) => {
              const citation = citations.find((item) => item.filename === source)
              return citation ? (
                <button
                  type="button"
                  className="assistant-reference-chip assistant-reference-chip--link"
                  key={source}
                  onClick={() => void openCitation(citation)}
                  title={citation.page ? `Open ${source} at page ${citation.page}` : `Open ${source}`}
                >
                  <span aria-hidden="true">📄</span>
                  <span>{source}</span>
                  <span aria-hidden="true">↗</span>
                </button>
              ) : (
                <span className="assistant-reference-chip" key={source}>
                  {source}
                </span>
              )
            })}
            {historical?.incidents.length ? (
              <span className="assistant-reference-chip assistant-reference-chip--historical">
                Historical Resolution
              </span>
            ) : null}
          </div>
        </section>
      )}
    </div>
  )
}
