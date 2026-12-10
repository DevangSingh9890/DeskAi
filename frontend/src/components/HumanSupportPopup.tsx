import { displayTicketNumber, type Ticket } from '../types/ticket'

interface HumanSupportPopupProps {
  displayId: string
  ticket: Ticket
  onClose: () => void
}

export function HumanSupportPopup({
  displayId,
  ticket,
  onClose,
}: HumanSupportPopupProps) {
  const serviceNowFailed = ticket.servicenow_integration_status === 'failed'

  return (
    <div className="handoff-confirmation-backdrop" role="presentation">
      <section
        className="handoff-confirmation"
        role="dialog"
        aria-modal="true"
        aria-labelledby="handoff-confirmation-title"
      >
        <button
          className="handoff-confirmation__close"
          type="button"
          aria-label="Close confirmation"
          onClick={onClose}
        >
          ×
        </button>
        <span className="handoff-confirmation__check" aria-hidden="true">✓</span>
        <h2 id="handoff-confirmation-title">Human Support Request Created</h2>
        <dl>
          <div><dt>Human Support Request</dt><dd>{displayId}</dd></div>
          <div><dt>DeskAI Ticket</dt><dd>{displayTicketNumber(ticket)}</dd></div>
          <div>
            <dt>ServiceNow Incident</dt>
            <dd>{ticket.servicenow_incident_number ?? 'Not available'}</dd>
          </div>
          <div><dt>Status</dt><dd>Waiting for Human Support Engineer</dd></div>
        </dl>
        {serviceNowFailed && (
          <p className="handoff-error" role="status">
            ServiceNow Sync Failed
            {ticket.servicenow_error && <>: {ticket.servicenow_error}</>}
          </p>
        )}
        {!serviceNowFailed && ticket.servicenow_error && (
          <p className="handoff-error" role="status">
            ServiceNow Integration Warning: {ticket.servicenow_error}
          </p>
        )}
        <p>Support Engineer will join shortly. Your conversation has been shared with the support team.</p>
        <button className="handoff-confirmation__action" type="button" onClick={onClose}>
          Open human support chat
        </button>
      </section>
    </div>
  )
}
