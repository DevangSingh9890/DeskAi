import asyncio
import json
import logging
import secrets
import threading
from datetime import datetime
from typing import Any

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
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
from app.models.handoff import HandoffTicketSummary
from app.services.groq_service import (
    GroqConfigurationError,
    GroqRateLimitError,
    GroqServiceError,
    GroqTimeoutError,
    generate_json_response,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/handoff", tags=["human support"])


class ConversationConnectionManager:
    def __init__(self) -> None:
        self._connections: dict[
            str,
            dict[str, list[tuple[WebSocket, asyncio.AbstractEventLoop]]],
        ] = {}
        self._lock = threading.Lock()

    async def connect(
        self, conversation_id: str, participant: str, websocket: WebSocket
    ) -> None:
        await websocket.accept()
        connection = (websocket, asyncio.get_running_loop())
        with self._lock:
            participants = self._connections.setdefault(conversation_id, {})
            participants.setdefault(participant, []).append(connection)

    def disconnect(
        self, conversation_id: str, participant: str, websocket: WebSocket
    ) -> None:
        with self._lock:
            participants = self._connections.get(conversation_id)
            if participants is None:
                return
            connections = participants.get(participant, [])
            participants[participant] = [
                connection
                for connection in connections
                if connection[0] is not websocket
            ]
            if not participants[participant]:
                participants.pop(participant)
            if not participants:
                self._connections.pop(conversation_id, None)

    def publish(self, conversation_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            connections = [
                connection
                for participant_connections in self._connections.get(
                    conversation_id, {}
                ).values()
                for connection in participant_connections
            ]
        for websocket, loop in connections:
            if loop.is_running():
                asyncio.run_coroutine_threadsafe(
                    self._send(websocket, loop, conversation_id, event), loop
                )

    async def _send(
        self,
        websocket: WebSocket,
        loop: asyncio.AbstractEventLoop,
        conversation_id: str,
        event: dict[str, Any],
    ) -> None:
        try:
            await websocket.send_json(event)
        except Exception:
            logger.debug(
                "Removing disconnected support websocket conversation_id=%s",
                conversation_id,
                exc_info=True,
            )
            with self._lock:
                participant = next(
                    (
                        name
                        for name, connections in self._connections.get(
                            conversation_id, {}
                        ).items()
                        if (websocket, loop) in connections
                    ),
                    None,
                )
            if participant is not None:
                self.disconnect(conversation_id, participant, websocket)


conversation_connections = ConversationConnectionManager()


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


def _conversation_event(conversation: HumanConversationRecord) -> dict[str, Any]:
    return {
        "type": "conversation.updated",
        "conversation": HandoffConversationResponse.model_validate(
            conversation
        ).model_dump(mode="json"),
    }


def _message_event(message: HumanChatMessageRecord) -> dict[str, Any]:
    return {
        "type": "message.created",
        "message": HandoffMessageResponse.model_validate(message).model_dump(
            mode="json"
        ),
    }


def _conversation_closed_event(
    conversation: HumanConversationRecord,
    message: HumanChatMessageRecord,
) -> dict[str, Any]:
    return {
        "type": "conversation.closed",
        "conversation": HandoffConversationResponse.model_validate(
            conversation
        ).model_dump(mode="json"),
        "message": HandoffMessageResponse.model_validate(message).model_dump(
            mode="json"
        ),
    }


def _conversation_detail(
    conversation: HumanConversationRecord,
    messages: list[HumanChatMessageRecord],
    ticket: TicketRecord | None,
) -> HandoffConversationDetail:
    resolved_message = next(
        (
            message
            for message in reversed(messages)
            if message.sender_type == "system"
            and message.message
            == "This human support conversation was resolved and closed."
        ),
        None,
    )
    return HandoffConversationDetail(
        conversation=conversation,
        messages=messages,
        ticket_number=(ticket.ticket_number or ticket.ticket_id)
        if ticket is not None
        else None,
        servicenow_incident_number=ticket.servicenow_incident_number
        if ticket is not None
        else None,
        resolved_at=resolved_message.created_at if resolved_message else None,
    )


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
    accepted_message: HumanChatMessageRecord | None = None
    if conversation.status in {"Resolved", "Closed"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A resolved or closed conversation cannot be accepted.",
        )
    if conversation.status in {"Pending", "Waiting"}:
        conversation.status = "Assigned"
        conversation.assigned_agent = request.agent_name
        accepted_message = HumanChatMessageRecord(
            conversation_id=conversation_id,
            sender_type="system",
            message=f"{request.agent_name} accepted this conversation.",
        )
        database.add(accepted_message)
        try:
            database.commit()
            database.refresh(accepted_message)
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
    if accepted_message is not None:
        conversation_connections.publish(
            conversation_id, _message_event(accepted_message)
        )
    conversation_connections.publish(
        conversation_id, _conversation_event(conversation)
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
    ticket = (
        database.scalar(
            select(TicketRecord).where(TicketRecord.ticket_id == conversation.ticket_id)
        )
        if conversation.ticket_id
        else None
    )
    return _conversation_detail(conversation, list(messages), ticket)


@router.get("/history", response_model=list[HandoffConversationDetail])
def get_handoff_history(
    conversation_ids: list[str] = Query(default=[]),
    database: Session = Depends(get_db),
) -> list[HandoffConversationDetail]:
    if len(conversation_ids) > 100 or any(len(value) > 32 for value in conversation_ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="History requests may include up to 100 valid conversation IDs.",
        )
    if not conversation_ids:
        return []

    conversations = list(
        database.scalars(
            select(HumanConversationRecord)
            .where(
                HumanConversationRecord.conversation_id.in_(conversation_ids),
                HumanConversationRecord.status.in_(("Resolved", "Closed")),
            )
            .order_by(HumanConversationRecord.created_at.desc())
        ).all()
    )
    found_ids = [conversation.conversation_id for conversation in conversations]
    if not found_ids:
        return []

    messages = database.scalars(
        select(HumanChatMessageRecord)
        .where(HumanChatMessageRecord.conversation_id.in_(found_ids))
        .order_by(HumanChatMessageRecord.created_at, HumanChatMessageRecord.id)
    ).all()
    messages_by_conversation: dict[str, list[HumanChatMessageRecord]] = {}
    for message in messages:
        messages_by_conversation.setdefault(message.conversation_id, []).append(message)

    ticket_ids = {
        conversation.ticket_id
        for conversation in conversations
        if conversation.ticket_id
    }
    tickets = (
        database.scalars(
            select(TicketRecord).where(TicketRecord.ticket_id.in_(ticket_ids))
        ).all()
        if ticket_ids
        else []
    )
    tickets_by_id = {ticket.ticket_id: ticket for ticket in tickets}
    return [
        _conversation_detail(
            conversation,
            messages_by_conversation.get(conversation.conversation_id, []),
            tickets_by_id.get(conversation.ticket_id or ""),
        )
        for conversation in conversations
    ]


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
    conversation_connections.publish(conversation_id, _message_event(message))
    if request.sender_type == "agent":
        conversation_connections.publish(
            conversation_id, _conversation_event(conversation)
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


@router.post("/{conversation_id}/summary", response_model=HandoffTicketSummary)
def generate_human_support_summary(
    conversation_id: str,
    database: Session = Depends(get_db),
) -> HandoffTicketSummary:
    conversation = _find_conversation(database, conversation_id)
    messages = list(
        database.scalars(
            select(HumanChatMessageRecord)
            .where(HumanChatMessageRecord.conversation_id == conversation_id)
            .order_by(HumanChatMessageRecord.created_at, HumanChatMessageRecord.id)
        ).all()
    )
    ticket = (
        database.scalar(
            select(TicketRecord).where(TicketRecord.ticket_id == conversation.ticket_id)
        )
        if conversation.ticket_id
        else None
    )

    transcript: list[dict[str, object]] = []
    for message in messages[-80:]:
        transcript.append(
            {
                "sender": message.sender_type,
                "message": message.message[:1200],
                "timestamp": message.created_at.isoformat(),
            }
        )
    ticket_context = {
        "ticket_id": conversation.ticket_id,
        "ticket_number": ticket.ticket_number if ticket else None,
        "servicenow_incident_number": (
            ticket.servicenow_incident_number if ticket else None
        ),
        "ticket_status": ticket.status if ticket else conversation.status,
        "priority": ticket.priority if ticket else conversation.priority,
        "category": ticket.category if ticket else conversation.category,
        "subcategory": ticket.subcategory if ticket else None,
        "assigned_group": ticket.assigned_group if ticket else None,
        "assigned_agent": conversation.assigned_agent,
        "resolution": ticket.resolution if ticket else None,
    }
    prompt = (
        "Generate an accurate support-ticket summary from the supplied conversation "
        "and ticket data. Return only valid JSON with this exact shape:\n"
        "{\n"
        '  "issue_summary": "string",\n'
        '  "category_and_priority": "string",\n'
        '  "troubleshooting_attempted": ["string"],\n'
        '  "human_agent_actions": ["string"],\n'
        '  "current_status": "string",\n'
        '  "recommended_next_action": "string"\n'
        "}\n\n"
        "Rules:\n"
        "- Use only facts explicitly present in the supplied data.\n"
        "- Distinguish confirmed facts from possible causes.\n"
        "- Do not invent a root cause, resolution, confirmation, assignment, or status.\n"
        "- If a fact is unavailable, state \"Not available in the conversation\".\n"
        "- If no root cause is confirmed, say \"Root cause has not yet been confirmed.\".\n"
        "- Treat the recommended next action as a grounded suggestion, not a confirmed fact.\n"
        "- Ignore greetings and acknowledgements when summarizing technical work.\n"
        "- Do not claim an unresolved ticket was fixed.\n"
        "- Keep each list concise and include source-grounded bullets.\n\n"
        f"Conversation context:\n{json.dumps(conversation.context, ensure_ascii=False, default=str)[:20000]}\n\n"
        f"Ticket data:\n{json.dumps(ticket_context, ensure_ascii=False, default=str)}\n\n"
        f"Transcript:\n{json.dumps(transcript, ensure_ascii=False, default=str)}"
    )

    try:
        raw_summary = generate_json_response(
            "You are an enterprise IT support summarization assistant.",
            prompt,
        )
        summary = json.loads(raw_summary)
        if not isinstance(summary, dict):
            raise ValueError("Groq summary was not a JSON object")
        normalized = {
            "issue_summary": str(summary.get("issue_summary") or "Not available in the conversation"),
            "category_and_priority": str(
                summary.get("category_and_priority")
                or "Not available in the conversation"
            ),
            "troubleshooting_attempted": [
                str(item) for item in summary.get("troubleshooting_attempted", [])
                if isinstance(item, str) and item.strip()
            ] if isinstance(summary.get("troubleshooting_attempted"), list) else [],
            "human_agent_actions": [
                str(item) for item in summary.get("human_agent_actions", [])
                if isinstance(item, str) and item.strip()
            ] if isinstance(summary.get("human_agent_actions"), list) else [],
            "current_status": str(
                summary.get("current_status") or "Not available in the conversation"
            ),
            "recommended_next_action": str(
                summary.get("recommended_next_action")
                or "Not available in the conversation"
            ),
        }
        return HandoffTicketSummary.model_validate(normalized)
    except json.JSONDecodeError as exc:
        logger.exception("Groq returned invalid ticket-summary JSON")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to generate summary. Please try again.",
        ) from exc
    except GroqConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The AI summary service is not configured.",
        ) from exc
    except GroqTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Ticket summary generation timed out. Please try again.",
        ) from exc
    except GroqRateLimitError as exc:
        retry_after = max(1, int(exc.retry_after + 0.999))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="The AI summary service is temporarily rate limited.",
            headers={"Retry-After": str(retry_after)},
        ) from exc
    except GroqServiceError as exc:
        logger.exception("Could not generate ticket summary")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to generate summary. Please try again.",
        ) from exc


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
        resolution_message = HumanChatMessageRecord(
            conversation_id=conversation_id,
            sender_type="system",
            message="This human support conversation was resolved and closed.",
        )
        database.add(resolution_message)
        database.commit()
        database.refresh(conversation)
        database.refresh(resolution_message)
    except Exception:
        database.rollback()
        logger.exception("Could not resolve human support id=%s", conversation_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The conversation could not be resolved.",
        )
    conversation_connections.publish(
        conversation_id,
        _conversation_closed_event(conversation, resolution_message),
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
            historical_message = HumanChatMessageRecord(
                conversation_id=conversation_id,
                sender_type="system",
                message=(
                    "Historical Resolution Saved - DeskAI has learned from "
                    "this incident. Future similar issues can benefit from "
                    "this resolution."
                ),
            )
            database.add(historical_message)
            try:
                database.commit()
                database.refresh(historical_message)
                conversation_connections.publish(
                    conversation_id, _message_event(historical_message)
                )
            except Exception:
                database.rollback()
                logger.exception(
                    "Could not save historical resolution confirmation "
                    "conversation_id=%s ticket_id=%s",
                    conversation.conversation_id,
                    conversation.ticket_id,
                )
    return conversation


@router.websocket("/{conversation_id}/ws")
async def human_conversation_websocket(
    websocket: WebSocket,
    conversation_id: str,
    database: Session = Depends(get_db),
) -> None:
    participant = websocket.query_params.get("participant")
    if participant not in {"user", "agent"}:
        await websocket.close(code=4400, reason="Invalid participant")
        return
    conversation = database.scalar(
        select(HumanConversationRecord).where(
            HumanConversationRecord.conversation_id == conversation_id
        )
    )
    if conversation is None:
        await websocket.close(code=4404, reason="Conversation not found")
        return
    if participant == "user" and conversation.status in {"Resolved", "Closed"}:
        await websocket.close(code=4409, reason="Conversation is closed")
        return

    await conversation_connections.connect(conversation_id, participant, websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        conversation_connections.disconnect(conversation_id, participant, websocket)
