import logging
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.ticket import (
    ADMIN_ASSIGNMENT_GROUPS,
    AdminTicketDetail,
    Ticket,
    TicketAssignmentRequest,
    TicketComment,
    TicketCommentCreateRequest,
    TicketPriority,
    TicketStatus,
    TicketStatusUpdateRequest,
    TicketUpdateRequest,
)
from app.repositories.ticket_repository import TicketRepository
from app.services.file_service import DocumentStorageError, list_documents
from app.services.ticket_errors import TicketNotFoundError, TicketServiceError
from app.services.ticket_service import TicketService
from app.services.historical_resolution_service import (
    HistoricalResolutionError,
    _get_collection,
    reindex_historical_resolutions,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def get_admin_ticket_service(database: Session = Depends(get_db)) -> TicketService:
    return TicketService(TicketRepository(database))


@router.get("/dashboard")
def admin_dashboard(
    service: TicketService = Depends(get_admin_ticket_service),
) -> dict[str, int]:
    try:
        metrics = service.get_analytics()
        documents = list_documents()
    except (TicketServiceError, DocumentStorageError) as exc:
        logger.exception("Admin dashboard data could not be loaded")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Dashboard data is unavailable.",
        ) from exc
    return {
        "total_tickets": metrics["total_tickets"],
        "open_tickets": metrics["open_tickets"],
        "resolved_tickets": metrics["resolved_tickets"],
        "high_priority_tickets": metrics["high_priority_tickets"],
        "knowledge_documents": len(documents),
    }


@router.get("/tickets")
def admin_list_tickets(
    search: str | None = Query(default=None, max_length=200),
    ticket_status: TicketStatus | None = Query(default=None, alias="status"),
    priority: TicketPriority | None = None,
    assignment_group: str | None = Query(default=None, max_length=150),
    sort_by: Literal[
        "ticket_id",
        "title",
        "priority",
        "status",
        "category",
        "assigned_group",
        "created_at",
        "updated_at",
    ] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    service: TicketService = Depends(get_admin_ticket_service),
) -> dict[str, object]:
    try:
        return service.list_admin_tickets(
            search=search,
            ticket_status=ticket_status,
            priority=priority,
            assignment_group=assignment_group,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )
    except TicketServiceError as exc:
        logger.exception("Admin tickets could not be listed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Tickets are unavailable.",
        ) from exc


@router.get("/tickets/{ticket_id}", response_model=AdminTicketDetail)
def admin_get_ticket(
    ticket_id: str,
    service: TicketService = Depends(get_admin_ticket_service),
) -> AdminTicketDetail:
    try:
        return service.get_admin_ticket(ticket_id)
    except TicketNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket was not found.",
        ) from exc
    except TicketServiceError as exc:
        logger.exception("Admin ticket details could not be loaded")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Ticket details are unavailable.",
        ) from exc


@router.put("/tickets/{ticket_id}/status", response_model=Ticket)
def admin_update_ticket_status(
    ticket_id: str,
    request: TicketStatusUpdateRequest,
    service: TicketService = Depends(get_admin_ticket_service),
) -> Ticket:
    try:
        return service.update_ticket(
            ticket_id,
            TicketUpdateRequest(status=request.status),
            actor=request.actor,
        )
    except TicketNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket was not found.",
        ) from exc
    except (TicketServiceError, ValueError) as exc:
        logger.exception("Ticket status could not be updated")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket status could not be updated.",
        ) from exc


@router.put("/tickets/{ticket_id}/assign", response_model=Ticket)
def admin_assign_ticket(
    ticket_id: str,
    request: TicketAssignmentRequest,
    service: TicketService = Depends(get_admin_ticket_service),
) -> Ticket:
    if request.assigned_group not in ADMIN_ASSIGNMENT_GROUPS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unsupported assignment group.",
        )
    try:
        return service.assign_ticket(
            ticket_id,
            request.assigned_group,
            actor=request.actor,
        )
    except TicketNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket was not found.",
        ) from exc
    except (TicketServiceError, ValueError) as exc:
        logger.exception("Ticket assignment could not be updated")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket assignment could not be updated.",
        ) from exc


@router.post(
    "/tickets/{ticket_id}/comments",
    response_model=TicketComment,
    status_code=status.HTTP_201_CREATED,
)
def admin_add_ticket_comment(
    ticket_id: str,
    request: TicketCommentCreateRequest,
    service: TicketService = Depends(get_admin_ticket_service),
) -> TicketComment:
    try:
        return service.add_ticket_comment(ticket_id, request.body, request.author)
    except TicketNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket was not found.",
        ) from exc
    except TicketServiceError as exc:
        logger.exception("Ticket comment could not be added")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The comment could not be added.",
        ) from exc


@router.get("/tickets/{ticket_id}/comments", response_model=list[TicketComment])
def admin_list_ticket_comments(
    ticket_id: str,
    service: TicketService = Depends(get_admin_ticket_service),
) -> list[TicketComment]:
    try:
        return service.list_ticket_comments(ticket_id)
    except TicketNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket was not found.",
        ) from exc
    except TicketServiceError as exc:
        logger.exception("Ticket comments could not be loaded")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Ticket comments are unavailable.",
        ) from exc


@router.get("/analytics")
def admin_ticket_analytics(
    service: TicketService = Depends(get_admin_ticket_service),
) -> dict[str, object]:
    try:
        return service.get_analytics()
    except TicketServiceError as exc:
        logger.exception("Ticket analytics could not be loaded")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Ticket analytics are unavailable.",
        ) from exc


def _historical_detail(
    ticket_id: str,
    document: str,
    metadata: dict[str, object],
) -> dict[str, object]:
    history: list[dict[str, object]] = []
    try:
        parsed_history = json.loads(str(metadata.get("retrieval_history") or "[]"))
        if isinstance(parsed_history, list):
            history = [
                item
                for item in parsed_history
                if isinstance(item, dict)
            ]
    except (TypeError, json.JSONDecodeError):
        history = []

    return {
        "ticket_id": ticket_id,
        "ticket_number": (
            metadata.get("deskai_ticket_number")
            or metadata.get("servicenow_incident_number")
            or ticket_id
        ),
        "issue_summary": metadata.get("issue_summary") or "",
        "resolution_summary": metadata.get("resolution_summary") or "",
        "category": metadata.get("category") or "Unclassified",
        "subcategory": metadata.get("subcategory") or "",
        "priority": metadata.get("priority") or "Medium",
        "created_at": metadata.get("created_at"),
        "resolution_date": metadata.get("resolution_date"),
        "embedding_status": metadata.get("embedding_status") or "embedded",
        "embedding_model": (
            metadata.get("embedding_model")
            or "sentence-transformers/all-MiniLM-L6-v2"
        ),
        "embedding_dimensions": 384,
        "usage_count": int(metadata.get("usage_count") or 0),
        "average_confidence": float(
            metadata.get("average_confidence") or 0.0
        ),
        "last_retrieved_at": metadata.get("last_retrieved_at") or None,
        "retrieval_history": history,
        "root_cause": metadata.get("root_cause") or "Not recorded.",
        "resolution": metadata.get("final_resolution") or "Not recorded.",
        "outcome": metadata.get("outcome") or "Outcome not recorded.",
        "conversation_summary": (
            metadata.get("conversation_summary")
            or "No Human Support conversation was recorded."
        ),
        "sources": [
            source
            for source in (
                metadata.get("servicenow_incident_number"),
                metadata.get("deskai_ticket_number"),
            )
            if isinstance(source, str) and source
        ],
        "full_document": document,
    }


@router.get("/historical-resolutions")
def admin_list_historical_resolutions(
    search: str | None = Query(default=None, max_length=200),
    category: str | None = Query(default=None, max_length=100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
) -> dict[str, object]:
    try:
        collection = _get_collection()
        stored = collection.get(
            include=["documents", "metadatas"],
        )
    except HistoricalResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Historical resolutions are unavailable.",
        ) from exc

    ids = stored.get("ids", [])
    documents = stored.get("documents") or []
    metadatas = stored.get("metadatas") or []
    items: list[dict[str, object]] = []
    for index, ticket_id in enumerate(ids):
        if index >= len(metadatas) or not isinstance(metadatas[index], dict):
            continue
        document = (
            documents[index]
            if index < len(documents) and isinstance(documents[index], str)
            else ""
        )
        metadata = metadatas[index]
        detail = _historical_detail(str(ticket_id), document, metadata)
        searchable = " ".join(
            str(detail.get(key) or "")
            for key in ("ticket_number", "issue_summary", "resolution_summary")
        ).lower()
        if search and search.strip().lower() not in searchable:
            continue
        if (
            category
            and str(detail.get("category", "")).lower()
            != category.strip().lower()
        ):
            continue
        items.append(detail)

    items.sort(
        key=lambda item: str(
            item.get("resolution_date")
            or item.get("created_at")
            or ""
        ),
        reverse=True,
    )
    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start:start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }


@router.get("/historical-resolutions/{ticket_id}")
def admin_get_historical_resolution(
    ticket_id: str,
) -> dict[str, object]:
    try:
        stored = _get_collection().get(
            ids=[ticket_id],
            include=["documents", "metadatas"],
        )
    except HistoricalResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Historical resolution details are unavailable.",
        ) from exc

    ids = stored.get("ids", [])
    if ticket_id not in ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Historical resolution was not found.",
        )
    index = ids.index(ticket_id)
    documents = stored.get("documents") or []
    metadatas = stored.get("metadatas") or []
    if index >= len(metadatas) or not isinstance(metadatas[index], dict):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Historical resolution was not found.",
        )
    document = (
        documents[index]
        if index < len(documents) and isinstance(documents[index], str)
        else ""
    )
    return _historical_detail(ticket_id, document, metadatas[index])


@router.post("/historical-resolutions/reindex")
def admin_reindex_historical_resolutions() -> dict[str, int]:
    try:
        return reindex_historical_resolutions()
    except HistoricalResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Historical resolutions could not be reindexed.",
        ) from exc


@router.delete("/historical-resolutions/{ticket_id}", status_code=204)
def admin_delete_historical_resolution(ticket_id: str) -> None:
    try:
        _get_collection().delete(ids=[ticket_id])
    except HistoricalResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Historical resolution could not be removed.",
        ) from exc


@router.get("/historical-resolutions-analytics")
def admin_historical_resolution_analytics() -> dict[str, object]:
    try:
        collection = _get_collection()
        stored = collection.get(include=["metadatas"])
    except HistoricalResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Historical resolution analytics are unavailable.",
        ) from exc

    metadatas = stored.get("metadatas") or []
    valid_metadatas = [
        metadata
        for metadata in metadatas
        if isinstance(metadata, dict)
    ]
    usage_counts = [
        int(metadata.get("usage_count") or 0)
        for metadata in valid_metadatas
    ]
    confidence_values = [
        float(metadata.get("average_confidence") or 0.0)
        for metadata in valid_metadatas
        if int(metadata.get("usage_count") or 0) > 0
    ]
    total_retrievals = sum(usage_counts)
    average_confidence = (
        sum(confidence_values) / len(confidence_values)
        if confidence_values
        else 0.0
    )
    most_reused = None
    highest_usage = 0
    for metadata in valid_metadatas:
        usage_count = int(metadata.get("usage_count") or 0)
        if usage_count > highest_usage:
            highest_usage = usage_count
            most_reused = {
                "ticket_id": metadata.get("deskai_ticket_number")
                or metadata.get("ticket_id"),
                "usage_count": usage_count,
                "issue_summary": metadata.get("issue_summary"),
            }

    return {
        "total_historical_resolutions": collection.count(),
        "total_retrievals": total_retrievals,
        "average_confidence": round(average_confidence, 4),
        "most_reused_resolution": most_reused,
        "resolution_success_rate": None,
    }
