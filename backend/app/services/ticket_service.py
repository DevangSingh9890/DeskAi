import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from typing import Any

from app.database.session import SessionLocal
from app.models.ticket import (
    AdminTicketDetail,
    SimilarTicket,
    Ticket,
    TicketComment,
    TicketCreateRequest,
    TicketStatusResponse,
    TicketUpdateRequest,
)
from app.repositories.ticket_repository import TicketRepository
from app.services.ticket_errors import (
    PendingApprovalNotFoundError,
    TicketNotFoundError,
    TicketServiceError,
)
from app.services.historical_resolution_service import (
    HistoricalResolutionError,
    index_resolved_ticket,
    remove_historical_resolution,
    search_historical_resolutions,
)
from app.services.servicenow_service import ServiceNowService

logger = logging.getLogger(__name__)
SIMILAR_TICKET_RELEVANCE_THRESHOLD = 0.60


class TicketService:
    def __init__(
        self,
        repository: TicketRepository | None = None,
        approval_ttl: timedelta = timedelta(minutes=30),
        servicenow_service: ServiceNowService | None = None,
        servicenow_enabled: bool = False,
    ) -> None:
        self._repository = repository or TicketRepository(SessionLocal)
        self._approval_ttl = approval_ttl
        self._servicenow_service = servicenow_service
        self._servicenow_enabled = servicenow_enabled

    def _integrate_servicenow(
        self,
        ticket: Ticket,
    ) -> Ticket:
        if not self._servicenow_enabled:
            return ticket

        service = self._servicenow_service or ServiceNowService()
        try:
            caller = service.get_user_details(service.username)
            caller_sys_id = caller.get("sys_id") if caller.get("success") else None
            if not caller_sys_id:
                reason = str(
                    caller.get("error")
                    or "Configured ServiceNow user lookup returned no sys_id."
                )
                logger.error(
                    "ServiceNow caller lookup failed ticket_id=%s error=%s",
                    ticket.ticket_id,
                    reason,
                )
                return self._record_servicenow_failure(ticket, reason)

            result = service.create_incident(
                short_description=ticket.title,
                description=ticket.description,
                priority=ticket.priority,
                category=ticket.category,
                caller_id=str(caller_sys_id),
            )
        except Exception as exc:
            logger.exception(
                "ServiceNow incident creation raised an unexpected exception "
                "ticket_id=%s",
                ticket.ticket_id,
            )
            return self._record_servicenow_failure(
                ticket,
                f"{type(exc).__name__}: {exc}",
            )

        if not result.get("success"):
            reason = str(
                result.get("error")
                or result.get("details")
                or "Unknown ServiceNow error"
            )
            logger.error(
                "ServiceNow incident creation failed ticket_id=%s "
                "error_code=%s status_code=%s reason=%s",
                ticket.ticket_id,
                result.get("error_code"),
                result.get("status_code"),
                reason,
            )
            return self._record_servicenow_failure(ticket, reason)

        incident_number = result.get("incident_number")
        sys_id = result.get("sys_id")
        reference_updates = {
            "servicenow_incident_number": (
                str(incident_number) if incident_number else None
            ),
            "servicenow_sys_id": str(sys_id) if sys_id else None,
            "servicenow_integration_status": "created",
            "servicenow_error": None,
        }
        updated = None
        try:
            updated = self._repository.set_servicenow_integration(
                ticket.ticket_id,
                incident_number=reference_updates["servicenow_incident_number"],
                sys_id=reference_updates["servicenow_sys_id"],
                status="created",
            )
        except TicketServiceError:
            logger.exception(
                "ServiceNow incident was created but its reference could not be "
                "stored ticket_id=%s incident_number=%s",
                ticket.ticket_id,
                incident_number,
            )
        if updated is None:
            logger.error(
                "ServiceNow reference was not persisted ticket_id=%s",
                ticket.ticket_id,
            )
            return ticket.model_copy(
                update={
                    **reference_updates,
                    "servicenow_error": (
                        "ServiceNow incident created, but its reference could "
                        "not be stored in the DeskAI database."
                    ),
                }
            )
        logger.info(
            "ServiceNow incident created ticket_id=%s incident_number=%s",
            ticket.ticket_id,
            incident_number,
        )
        return updated

    def _record_servicenow_failure(
        self,
        ticket: Ticket,
        reason: str,
    ) -> Ticket:
        try:
            updated = self._repository.set_servicenow_integration(
                ticket.ticket_id,
                status="failed",
                error=reason,
            )
        except TicketServiceError:
            logger.exception(
                "ServiceNow failure could not be stored ticket_id=%s",
                ticket.ticket_id,
            )
            updated = None
        if updated is not None:
            return updated
        return ticket.model_copy(
            update={
                "servicenow_integration_status": "failed",
                "servicenow_error": reason,
            }
        )

    def create_ticket(self, request: TicketCreateRequest) -> Ticket:
        ticket = self._repository.create(request)
        logger.info("Ticket Created ticket_id=%s", ticket.ticket_id)
        return self._integrate_servicenow(ticket)

    def get_ticket(self, ticket_id: str) -> Ticket:
        ticket = self._repository.get(ticket_id)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} was not found.")
        return ticket

    def list_tickets(self) -> list[Ticket]:
        return self._repository.list_tickets()

    def list_admin_tickets(
        self,
        *,
        search: str | None,
        ticket_status: str | None,
        priority: str | None,
        assignment_group: str | None,
        sort_by: str,
        sort_order: str,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        return self._repository.list_admin_tickets(
            search=search,
            ticket_status=ticket_status,
            priority=priority,
            assignment_group=assignment_group,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )

    def get_admin_ticket(self, ticket_id: str) -> AdminTicketDetail:
        ticket = self._repository.get_admin_details(ticket_id)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} was not found.")
        return ticket

    def update_ticket(
        self,
        ticket_id: str,
        request: TicketUpdateRequest,
        *,
        actor: str = "System",
    ) -> Ticket:
        ticket, _ = self.update_ticket_with_index_status(
            ticket_id,
            request,
            actor=actor,
        )
        return ticket

    def update_ticket_with_index_status(
        self,
        ticket_id: str,
        request: TicketUpdateRequest,
        *,
        actor: str = "System",
    ) -> tuple[Ticket, bool]:
        changes = request.model_dump(exclude_unset=True)
        if not changes:
            raise ValueError("At least one ticket field must be provided.")
        ticket = self._repository.update(ticket_id, changes, actor=actor)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} was not found.")
        logger.info("Ticket Updated ticket_id=%s", ticket.ticket_id)
        indexed = False
        if ticket.status in {"Resolved", "Closed"}:
            try:
                index_resolved_ticket(ticket)
                indexed = True
            except HistoricalResolutionError:
                logger.exception(
                    "Resolved ticket could not be added to historical knowledge "
                    "ticket_id=%s",
                    ticket.ticket_id,
                )
        elif "status" in changes:
            try:
                remove_historical_resolution(ticket.ticket_id)
            except HistoricalResolutionError:
                logger.exception(
                    "Historical knowledge could not be removed for active ticket "
                    "ticket_id=%s",
                    ticket.ticket_id,
                )
        return ticket, indexed

    def assign_ticket(
        self,
        ticket_id: str,
        assigned_group: str,
        *,
        actor: str = "System",
    ) -> Ticket:
        return self.update_ticket(
            ticket_id,
            TicketUpdateRequest(assigned_group=assigned_group),
            actor=actor,
        )

    def list_ticket_comments(self, ticket_id: str) -> list[TicketComment]:
        comments = self._repository.list_comments(ticket_id)
        if comments is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} was not found.")
        return comments

    def add_ticket_comment(
        self, ticket_id: str, body: str, author: str
    ) -> TicketComment:
        comment = self._repository.add_comment(ticket_id, body, author)
        if comment is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} was not found.")
        return comment

    def get_ticket_status(self, ticket_id: str) -> TicketStatusResponse:
        ticket = self.get_ticket(ticket_id)
        logger.info("Ticket Status Retrieved ticket_id=%s", ticket_id)
        return TicketStatusResponse(
            ticket_id=ticket.ticket_id,
            status=ticket.status,
            assigned_group=ticket.assigned_group,
            updated_at=ticket.updated_at,
        )

    def search_similar_tickets(
        self,
        query: str,
        *,
        category: str | None = None,
        subcategory: str | None = None,
        priority: str | None = None,
        limit: int = 5,
    ) -> list[SimilarTicket]:
        logger.info(
            "Similar historical incidents searched query=%r "
            "category_hint=%s priority_hint=%s",
            query[:160],
            category,
            priority,
        )
        try:
            results = search_historical_resolutions(
                query,
                top_k=limit,
                relevance_threshold=SIMILAR_TICKET_RELEVANCE_THRESHOLD,
                category=category,
                subcategory=subcategory,
                priority=priority,
            )
        except HistoricalResolutionError as exc:
            logger.error("Similar historical incident search failed: %s", exc)
            raise TicketServiceError(
                "Similar historical incident search is unavailable."
            ) from exc

        similar_tickets: list[SimilarTicket] = []
        for result in results:
            metadata = result.get("metadata")
            if not isinstance(metadata, dict):
                logger.warning(
                    "Skipping historical incident with invalid metadata id=%s",
                    result.get("id"),
                )
                continue

            ticket_id = result["id"]
            ticket_number = (
                metadata.get("deskai_ticket_number")
                or metadata.get("servicenow_incident_number")
                or ticket_id
            )
            resolution = metadata.get("final_resolution")
            if resolution == "Not recorded.":
                resolution = None
            similar_tickets.append(
                SimilarTicket(
                    ticket_id=ticket_id,
                    ticket_number=ticket_number,
                    category=metadata["category"],
                    subcategory=metadata.get("subcategory"),
                    priority=metadata["priority"],
                    summary=metadata["issue_summary"],
                    resolution=resolution,
                    score=(
                        round(float(result.get("score") or 0.0), 4)
                        if result.get("score") is not None
                        else None
                    ),
                    confidence=(
                        round(float(result.get("confidence") or 0.0), 4)
                        if result.get("confidence") is not None
                        else None
                    ),
                    confidence_label=str(
                        result.get("confidence_label") or "Low"
                    ),
                    created_at=metadata.get("created_at"),
                    resolution_date=metadata.get("resolution_date"),
                    usage_count=int(metadata.get("usage_count") or 0),
                    average_confidence=float(
                        metadata.get("average_confidence") or 0.0
                    ),
                    last_retrieved_at=metadata.get("last_retrieved_at") or None,
                    ranking_score=(
                        round(float(result.get("ranking_score") or 0.0), 4)
                        if result.get("ranking_score") is not None
                        else None
                    ),
                    match_reasons=result.get("match_reasons") or [],
                )
            )
        return similar_tickets

    def request_ticket_approval(
        self,
        message: str,
        classification: Mapping[str, object],
        *,
        knowledge_sources: list[str] | None = None,
        similar_incidents: list[dict[str, Any]] | None = None,
        ai_recommendation: str | None = None,
    ) -> str:
        request = TicketCreateRequest(
            title=str(classification["issue"]),
            description=message,
            priority=classification["priority"],
            category=str(classification["category"]),
            subcategory=str(classification["subcategory"]),
            assigned_group=str(classification["assigned_group"]),
            created_by="user",
            impact=(
                str(classification["impact"])
                if classification.get("impact") is not None
                else None
            ),
            ai_recommendation=ai_recommendation,
            knowledge_sources=knowledge_sources or [],
            similar_incidents=similar_incidents or [],
        )
        approval_id = token_urlsafe(24)
        now = datetime.now(timezone.utc)
        self._repository.create_approval(
            approval_id,
            message,
            request,
            now + self._approval_ttl,
        )
        logger.info("Approval Requested approval_id=%s", approval_id)
        return approval_id

    def approve_ticket(self, approval_id: str | None, message: str) -> Ticket:
        ticket = self._repository.approve(approval_id, message)
        logger.info("Ticket Created ticket_id=%s after approval", ticket.ticket_id)
        return self._integrate_servicenow(ticket)

    def reject_ticket_approval(
        self, approval_id: str | None, message: str
    ) -> None:
        self._repository.reject(approval_id, message)
        logger.info("Ticket recommendation rejected")

    def get_analytics(self) -> dict[str, Any]:
        return self._repository.analytics()


ticket_service = TicketService(
    servicenow_service=ServiceNowService(),
    servicenow_enabled=True,
)
