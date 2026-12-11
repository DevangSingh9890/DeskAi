import { api } from './api'

export interface HistoricalResolutionRecord {
  ticket_id: string
  ticket_number: string
  issue_summary: string
  resolution_summary: string
  category: string
  subcategory: string
  priority: string
  created_at: string | null
  resolution_date: string | null
  embedding_status: string
  embedding_model: string
  embedding_dimensions: number
  usage_count: number
  average_confidence: number
  last_retrieved_at: string | null
  retrieval_history: Array<{
    retrieved_at: string
    confidence: number
  }>
  root_cause: string
  resolution: string
  outcome: string
  conversation_summary: string
  sources: string[]
  full_document: string
}

export interface HistoricalResolutionList {
  items: HistoricalResolutionRecord[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface HistoricalResolutionAnalytics {
  total_historical_resolutions: number
  total_retrievals: number
  average_confidence: number
  most_reused_resolution: {
    ticket_id: string
    usage_count: number
    issue_summary: string
  } | null
  resolution_success_rate: number | null
}

export async function getHistoricalResolutions(
  search = '',
  category = '',
  page = 1,
  pageSize = 10,
): Promise<HistoricalResolutionList> {
  const { data } = await api.get<HistoricalResolutionList>(
    '/api/admin/historical-resolutions',
    {
      params: {
        search: search.trim() || undefined,
        category: category || undefined,
        page,
        page_size: pageSize,
      },
    },
  )
  return data
}

export async function getHistoricalResolution(
  ticketId: string,
): Promise<HistoricalResolutionRecord> {
  const { data } = await api.get<HistoricalResolutionRecord>(
    `/api/admin/historical-resolutions/${encodeURIComponent(ticketId)}`,
  )
  return data
}

export async function deleteHistoricalResolution(
  ticketId: string,
): Promise<void> {
  await api.delete(
    `/api/admin/historical-resolutions/${encodeURIComponent(ticketId)}`,
  )
}

export async function getHistoricalResolutionAnalytics(): Promise<HistoricalResolutionAnalytics> {
  const { data } = await api.get<HistoricalResolutionAnalytics>(
    '/api/admin/historical-resolutions-analytics',
  )
  return data
}
