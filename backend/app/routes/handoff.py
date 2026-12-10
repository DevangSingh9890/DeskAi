import logging
import secrets
from datetime import datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import (
    HumanChatMessageRecord,
    HumanConversationRecord,
    TicketRecord,
)
from app.database.session import get_db
from app.models.handoff import (
    HandoffAcceptRequest,
    HandoffConversationDetail,
    HandoffConversationResponse,
    HandoffMessageResponse,
    HandoffQueueItem,
    HandoffRequest,
    HandoffSendMessageRequest,
)
from app.models.ticket import TicketUpdateRequest
from app.repositories.ticket_repository import TicketRepository
from app.services.ticket_errors import TicketNotFoundError, TicketServiceError
from app.services.ticket_service import TicketService
from app.services.servicenow_service import ServiceNowService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/handoff", tags=["human support"])


def _find_conversation(
    database: Session, conversation_id: str
) -> HumanConversationRecord:
    conversation = database.scalar(
        select(HumanConversationRecord).where(
            HumanConversationRecord.conversation_id == conversation_id
        )
    )
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Human support conversation was not found.",
        )
    return conversation


def _format_transcript_message(
    role: str,
    content: str,
    timestamp: datetime | None = None,
) -> str:
    labels = {
        "user": "USER",
        "assistant": "DESKAI",
        "agent": "HUMAN AGENT",
        "system": "SYSTEM",
    }
    formatted = f"[{labels.get(role, 'SYSTEM')}]\n{content.strip()}"
    if timestamp is not None:
        formatted += f"\nTimestamp: {timestamp.isoformat()}"
    return formatted


def _format_ai_summary(context: dict[str, object]) -> str:
    summary_parts: list[str] = []
    direct_summary = context.get("ai_summary")
    if isinstance(direct_summary, str) and direct_summary.strip():
        summary_parts.append(direct_summary.strip())

    recommendation = context.get("ticket_recommendation")
    if isinstance(recommendation, dict):
        reason = recommendation.get("reason")
        if isinstance(reason, str) and reason.strip():
            summary_parts.append(f"Recommendation: {reason.strip()}")

    troubleshooting = context.get("troubleshooting")
    if isinstance(troubleshooting, dict):
        for field, label in (
            ("summary", "Summary"),
            ("likely_cause", "Likely cause"),
            ("recommended_action", "Recommended action"),
            ("escalation_recommendation", "Escalation recommendation"),
        ):
            value = troubleshooting.get(field)
            if isinstance(value, str) and value.strip():
                summary_parts.append(f"{label}: {value.strip()}")
        steps = troubleshooting.get("troubleshooting_steps")
        if isinstance(steps, list):
            valid_steps = [
                step.strip()
                for step in steps
                if isinstance(step, str) and step.strip()
            ]
            if valid_steps:
                summary_parts.append(
                    "Troubleshooting performed: " + "; ".join(valid_steps)
                )

    return "\n".join(dict.fromkeys(summary_parts)) or "No AI summary was provided."


def _sync_servicenow_work_notes(
    database: Session,
    conversation: HumanConversationRecord,
    notes: list[str],
) -> None:
    if not conversation.ticket_id:
        logger.info(
            "Skipping ServiceNow conversation sync; no linked ticket "
            "conversation_id=%s",
            conversation.conversation_id,
        )
        return

    ticket = database.scalar(
        select(TicketRecord).where(TicketRecord.ticket_id == conversation.ticket_id)
    )
    if ticket is None or not ticket.servicenow_incident_number:
        logger.info(
            "Skipping ServiceNow conversation sync; linked ticket has no "
            "ServiceNow incident conversation_id=%s ticket_id=%s",
            conversation.conversation_id,
            conversation.ticket_id,
        )
        return

    try:
        with ServiceNowService() as service:
            for note in notes:
                result = service.update_incident(
                    ticket.servicenow_incident_number,
                    work_notes=note,
                )
                if not result.get("success"):
                    logger.error(
                        "ServiceNow conversation sync failed "
                        "conversation_id=%s incident_number=%s "
                        "error_code=%s status_code=%s reason=%s",
                        conversation.conversation_id,
                        ticket.servicenow_incident_number,
                        result.get("error_code"),
                        result.get("status_code"),
                        result.get("error") or result.get("details"),
                    )
    except Exception:
        logger.exception(
            "ServiceNow conversation sync raised an exception "
            "conversation_id=%s incident_number=%s",
            conversation.conversation_id,
            ticket.servicenow_incident_number,
        )


@router.post(
    "/request",
    response_model=HandoffConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_handoff_request(
    request: HandoffRequest,
    database: Session = Depends(get_db),
) -> HumanConversationRecord:
    latest_user_message = next(
        (message for message in reversed(request.messages) if message.role == "user"),
        None,
    )
    if latest_user_message is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The conversation must contain a user message.",
        )

    conversation = HumanConversationRecord(
        conversation_id=f"HUM-{secrets.token_hex(4).upper()}",
        status="Pending",
        ticket_id=request.ticket_id,
        priority=request.priority,
        category=request.category,
        context={
            **request.context,
            "conversation_history": [
                message.model_dump(mode="json") for message in request.messages
            ],
        },
    )
    database.add(conversation)
    try:
        database.flush()
        for message in request.messages:
            database.add(
                HumanChatMessageRecord(
                    conversation_id=conversation.conversation_id,
                    sender_type="user" if message.role == "user" else "agent",
                    message=message.content,
                    **(
                        {"created_at": message.timestamp}
                        if message.timestamp is not None
                        else {}
                    ),
                )
            )
        database.add(
            HumanChatMessageRecord(
                conversation_id=conversation.conversation_id,
                sender_type="system",
                message="Human support request created. Waiting for a support engineer.",
            )
        )
        database.commit()
        database.refresh(conversation)
    except Exception:
        database.rollback()
        logger.exception("Could not create human support request")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The human support request could not be created.",
        )

    initial_notes = [
        f"[DESKAI ESCALATION]\n"
        f"Human Support conversation {conversation.conversation_id} was created."
        f"\nLinked DeskAI ticket: {conversation.ticket_id or 'None'}",
        f"[AI SUMMARY]\n{_format_ai_summary(request.context)}",
    ]
    initial_notes.extend(
        _format_transcript_message(
            message.role,
            message.content,
            message.timestamp,
        )
        for message in request.messages
    )
    _sync_servicenow_work_notes(database, conversation, initial_notes)
    return conversation


@router.get("/requests", response_model=list[HandoffQueueItem])
def list_handoff_requests(
    status_filter: str | None = Query(default=None, alias="status", max_length=40),
    database: Session = Depends(get_db),
) -> list[HumanConversationRecord]:
    statement = select(HumanConversationRecord).order_by(
        HumanConversationRecord.created_at.desc()
    )
    if status_filter:
        statement = statement.where(HumanConversationRecord.status == status_filter)
    return list(database.scalars(statement).all())


@router.post(
    "/{conversation_id}/accept", response_model=HandoffConversationResponse
)
def accept_handoff_request(
    conversation_id: str,
    request: HandoffAcceptRequest = Body(default=HandoffAcceptRequest()),
    database: Session = Depends(get_db),
) -> HumanConversationRecord:
    conversation = _find_conversation(database, conversation_id)
    if conversation.status in {"Resolved", "Closed"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A resolved or closed conversation cannot be accepted.",
        )
    if conversation.status in {"Pending", "Waiting"}:
        conversation.status = "Assigned"
        conversation.assigned_agent = request.agent_name
        database.add(
            HumanChatMessageRecord(
                conversation_id=conversation_id,
                sender_type="system",
                message=f"{request.agent_name} accepted this conversation.",
            )
        )
        try:
            database.commit()
        except Exception:
            database.rollback()
            logger.exception(
                "Could not assign human support conversation id=%s", conversation_id
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="The conversation could not be accepted.",
            )
    if conversation.status == "Assigned":
        conversation.status = "In Progress"
        try:
            database.commit()
            database.refresh(conversation)
        except Exception:
            database.rollback()
            logger.exception(
                "Could not accept human support conversation id=%s", conversation_id
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="The conversation could not be accepted.",
            )
    return conversation


@router.get(
    "/{conversation_id}/messages", response_model=HandoffConversationDetail
)
def get_handoff_messages(
    conversation_id: str,
    database: Session = Depends(get_db),
) -> HandoffConversationDetail:
    conversation = _find_conversation(database, conversation_id)
    messages = database.scalars(
        select(HumanChatMessageRecord)
        .where(HumanChatMessageRecord.conversation_id == conversation_id)
        .order_by(HumanChatMessageRecord.created_at, HumanChatMessageRecord.id)
    ).all()
    return HandoffConversationDetail(
        conversation=conversation,
        messages=messages,
    )


@router.post(
    "/{conversation_id}/messages",
    response_model=HandoffMessageResponse,
    status_code=status.HTTP_201_CREATED,
)
def send_handoff_message(
    conversation_id: str,
    request: HandoffSendMessageRequest,
    database: Session = Depends(get_db),
) -> HumanChatMessageRecord:
    conversation = _find_conversation(database, conversation_id)
    if conversation.status in {"Resolved", "Closed"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Messages cannot be sent to a resolved or closed conversation.",
        )
    if request.sender_type == "agent" and conversation.status in {
        "Pending",
        "Waiting",
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Accept the conversation before replying as a support engineer.",
        )
    message = HumanChatMessageRecord(
        conversation_id=conversation_id,
        sender_type=request.sender_type,
        message=request.message,
    )
    database.add(message)
    if request.sender_type == "agent":
        conversation.status = "In Progress"
    try:
        database.commit()
        database.refresh(message)
    except Exception:
        database.rollback()
        logger.exception(
            "Could not save human support message id=%s", conversation_id
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The message could not be sent.",
        )
    _sync_servicenow_work_notes(
        database,
        conversation,
        [
            _format_transcript_message(
                request.sender_type,
                message.message,
                message.created_at,
            ),
        ],
    )
    return message


@router.get("/{conversation_id}/status", response_model=HandoffConversationResponse)
def get_handoff_status(
    conversation_id: str,
    database: Session = Depends(get_db),
) -> HumanConversationRecord:
    return _find_conversation(database, conversation_id)


@router.post(
    "/{conversation_id}/resolve", response_model=HandoffConversationResponse
)
def resolve_handoff_request(
    conversation_id: str,
    database: Session = Depends(get_db),
) -> HumanConversationRecord:
    conversation = _find_conversation(database, conversation_id)
    if conversation.status in {"Pending", "Waiting"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Accept the conversation before resolving it.",
        )
    if conversation.status == "Closed":
        return conversation
    conversation.status = "Resolved"
    try:
        database.flush()
        conversation.status = "Closed"
        database.add(
            HumanChatMessageRecord(
                conversation_id=conversation_id,
                sender_type="system",
                message="This human support conversation was resolved and closed.",
            )
        )
        database.commit()
        database.refresh(conversation)
    except Exception:
        database.rollback()
        logger.exception("Could not resolve human support id=%s", conversation_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The conversation could not be resolved.",
        )
    _sync_servicenow_work_notes(
        database,
        conversation,
        [
            "[RESOLUTION]\n"
            f"Human Support conversation {conversation.conversation_id} "
            "was resolved and closed."
        ],
    )
    database.commit()
    if conversation.ticket_id:
        try:
            _, indexed = TicketService(
                TicketRepository(database)
            ).update_ticket_with_index_status(
                conversation.ticket_id,
                TicketUpdateRequest(status="Closed"),
                actor="Human Support",
            )
        except TicketNotFoundError:
            logger.warning(
                "Resolved conversation has no matching DeskAI ticket "
                "conversation_id=%s ticket_id=%s",
                conversation.conversation_id,
                conversation.ticket_id,
            )
            indexed = False
        except (TicketServiceError, ValueError):
            logger.exception(
                "Could not close or index linked ticket "
                "conversation_id=%s ticket_id=%s",
                conversation.conversation_id,
                conversation.ticket_id,
            )
            indexed = False

        if indexed:
            database.add(
                HumanChatMessageRecord(
                    conversation_id=conversation_id,
                    sender_type="system",
                    message=(
                        "Historical Resolution Saved - DeskAI has learned from "
                        "this incident. Future similar issues can benefit from "
                        "this resolution."
                    ),
                )
            )
            try:
                database.commit()
            except Exception:
                database.rollback()
                logger.exception(
                    "Could not save historical resolution confirmation "
                    "conversation_id=%s ticket_id=%s",
                    conversation.conversation_id,
                    conversation.ticket_id,
                )
    return conversation
