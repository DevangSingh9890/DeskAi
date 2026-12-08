import { displayTicketNumber, type Ticket } from '../types/ticket'

interface TicketCreatedCardProps {
  ticket: Ticket
}

export function TicketCreatedCard({ ticket }: TicketCreatedCardProps) {
  const serviceNowFailed = ticket.servicenow_integration_status === 'failed'

  return (
    <section
      className={`ticket-created-card${serviceNowFailed ? ' ticket-created-card--sync-failed' : ''}`}
      aria-label="Ticket created"
    >
      <div className="ticket-created-heading">
        <span className="ticket-created-check" aria-hidden="true">✓</span>
        <div>
          <p>DeskAI Ticket Created</p>
          <h4>{displayTicketNumber(ticket)}</h4>
        </div>
      </div>
      <dl className="ticket-created-details">
        <div>
          <dt>Status</dt>
          <dd><span className="ticket-status-pill ticket-status-pill--open">{ticket.status}</span></dd>
        </div>
        {ticket.servicenow_incident_number && (
          <div>
            <dt>ServiceNow Incident</dt>
            <dd>{ticket.servicenow_incident_number}</dd>
          </div>
        )}
      </dl>
      {serviceNowFailed && (
        <p className="ticket-created-sync-error" role="status">
          ServiceNow Sync Failed
          {ticket.servicenow_error && <>: {ticket.servicenow_error}</>}
        </p>
      )}
      {!serviceNowFailed && ticket.servicenow_error && (
        <p className="ticket-created-sync-error" role="status">
          ServiceNow reference warning: {ticket.servicenow_error}
        </p>
      )}
    </section>
  )
}
