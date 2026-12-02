import { api } from './api'
import {
  fetchCachedData,
  getCachedData,
  invalidateCachedData,
  invalidateCachedDataByPrefix,
} from './dataCache'
import type {
  AdminDashboardSummary,
  AdminTicketDetail,
  AdminTicketPage,
  Ticket,
  TicketAnalytics,
  TicketComment,
  TicketPriority,
  TicketStatus,
} from '../types/ticket'

export interface AdminTicketFilters {
  search: string
  status: TicketStatus | 'All'
  priority: TicketPriority | 'All'
  assignmentGroup: string
  sortBy: 'created_at' | 'updated_at' | 'priority' | 'status' | 'ticket_id'
  sortOrder: 'asc' | 'desc'
  page: number
  pageSize: number
}

const dashboardCacheKey = 'admin:dashboard'
const analyticsCacheKey = 'admin:analytics'

function ticketListCacheKey(filters: AdminTicketFilters): string {
  return `admin:tickets:${JSON.stringify(filters)}`
}

export function getCachedAdminDashboard(): AdminDashboardSummary | undefined {
  return getCachedData<AdminDashboardSummary>(dashboardCacheKey)
}

export function getCachedAdminAnalytics(): TicketAnalytics | undefined {
  return getCachedData<TicketAnalytics>(analyticsCacheKey)
}

export function getCachedAdminTickets(
  filters: AdminTicketFilters,
): AdminTicketPage | undefined {
  return getCachedData<AdminTicketPage>(ticketListCacheKey(filters))
}

export function getAdminDashboard(forceRefresh = false): Promise<AdminDashboardSummary> {
  return fetchCachedData(
    dashboardCacheKey,
    async () => {
      const { data } = await api.get<AdminDashboardSummary>('/api/admin/dashboard')
      return data
    },
    forceRefresh,
  )
}

export function getAdminTickets(
  filters: AdminTicketFilters,
  forceRefresh = false,
): Promise<AdminTicketPage> {
  return fetchCachedData(
    ticketListCacheKey(filters),
    async () => {
      const { data } = await api.get<AdminTicketPage>('/api/admin/tickets', {
        params: {
          search: filters.search || undefined,
          status: filters.status === 'All' ? undefined : filters.status,
          priority: filters.priority === 'All' ? undefined : filters.priority,
          assignment_group: filters.assignmentGroup || undefined,
          sort_by: filters.sortBy,
          sort_order: filters.sortOrder,
          page: filters.page,
          page_size: filters.pageSize,
        },
      })
      return data
    },
    forceRefresh,
  )
}

export function getCachedAdminTicket(
  ticketId: string,
): AdminTicketDetail | undefined {
  return getCachedData<AdminTicketDetail>(`admin:ticket:${ticketId}`)
}

export function getCachedAdminTicketComments(
  ticketId: string,
): TicketComment[] | undefined {
  return getCachedData<TicketComment[]>(`admin:ticket-comments:${ticketId}`)
}

export function getAdminTicket(
  ticketId: string,
  forceRefresh = false,
): Promise<AdminTicketDetail> {
  return fetchCachedData(
    `admin:ticket:${ticketId}`,
    async () => {
      const { data } = await api.get<AdminTicketDetail>(
        `/api/admin/tickets/${encodeURIComponent(ticketId)}`,
      )
      return data
    },
    forceRefresh,
  )
}

export function getAdminTicketComments(
  ticketId: string,
  forceRefresh = false,
): Promise<TicketComment[]> {
  return fetchCachedData(
    `admin:ticket-comments:${ticketId}`,
    async () => {
      const { data } = await api.get<TicketComment[]>(
        `/api/admin/tickets/${encodeURIComponent(ticketId)}/comments`,
      )
      return data
    },
    forceRefresh,
  )
}

export async function updateAdminTicketStatus(
  ticketId: string,
  ticketStatus: TicketStatus,
): Promise<Ticket> {
  const { data } = await api.put<Ticket>(
    `/api/admin/tickets/${encodeURIComponent(ticketId)}/status`,
    { status: ticketStatus },
  )
  invalidateTicketData(ticketId)
  return data
}

export async function assignAdminTicket(
  ticketId: string,
  assignedGroup: string,
): Promise<Ticket> {
  const { data } = await api.put<Ticket>(
    `/api/admin/tickets/${encodeURIComponent(ticketId)}/assign`,
    { assigned_group: assignedGroup },
  )
  invalidateTicketData(ticketId)
  return data
}

export async function addAdminTicketComment(
  ticketId: string,
  body: string,
): Promise<TicketComment> {
  const { data } = await api.post<TicketComment>(
    `/api/admin/tickets/${encodeURIComponent(ticketId)}/comments`,
    { body },
  )
  invalidateTicketData(ticketId)
  return data
}

export function getAdminAnalytics(forceRefresh = false): Promise<TicketAnalytics> {
  return fetchCachedData(
    analyticsCacheKey,
    async () => {
      const { data } = await api.get<TicketAnalytics>('/api/admin/analytics')
      return data
    },
    forceRefresh,
  )
}

function invalidateTicketData(ticketId: string): void {
  invalidateCachedData(dashboardCacheKey)
  invalidateCachedData(analyticsCacheKey)
  invalidateCachedDataByPrefix('admin:tickets:')
  invalidateCachedData(`admin:ticket:${ticketId}`)
  invalidateCachedData(`admin:ticket-comments:${ticketId}`)
}
