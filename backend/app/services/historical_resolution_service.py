import logging
from collections import Counter
from threading import Lock
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.database.models import HumanChatMessageRecord, HumanConversationRecord
from app.database.session import SessionLocal
from app.models.ticket import Ticket
from app.services.rag_service import EmbeddingService, VectorStoreError

logger = logging.getLogger(__name__)

COLLECTION_NAME = "resolved_incidents"
RESOLVED_STATUSES = {"Resolved", "Closed"}
_collection: Any | None = None
_collection_lock = Lock()


class HistoricalResolutionError(RuntimeError):
    """Raised when historical resolution indexing or search is unavailable."""


def _get_collection() -> Any:
    global _collection
    if _collection is None:
        with _collection_lock:
            if _collection is None:
                try:
                    import chromadb
                    from chromadb.config import Settings as ChromaSettings

                    persist_directory = settings.CHROMA_PERSIST_DIRECTORY.resolve()
                    persist_directory.mkdir(parents=True, exist_ok=True)
                    client = chromadb.PersistentClient(
                        path=str(persist_directory),
                        settings=ChromaSettings(anonymized_telemetry=False),
                    )
                    _collection = client.get_or_create_collection(
                        name=COLLECTION_NAME,
                        metadata={"hnsw:space": "cosine"},
                    )
                except Exception as exc:
                    logger.exception(
                        "Could not initialize historical resolution collection"
                    )
                    raise HistoricalResolutionError(
                        "Historical resolution storage is unavailable."
                    ) from exc
    return _collection


def _load_conversation_data(
    ticket_id: str,
) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    try:
        with SessionLocal() as database:
            conversations = database.scalars(
                select(HumanConversationRecord)
                .where(HumanConversationRecord.ticket_id == ticket_id)
                .order_by(HumanConversationRecord.created_at)
            ).all()
            conversation_ids = [
                conversation.conversation_id for conversation in conversations
            ]
            if not conversation_ids:
                return [], [], []

            stored_messages = database.scalars(
                select(HumanChatMessageRecord)
                .where(
                    HumanChatMessageRecord.conversation_id.in_(conversation_ids)
                )
                .order_by(
                    HumanChatMessageRecord.created_at,
                    HumanChatMessageRecord.id,
                )
            ).all()
    except SQLAlchemyError as exc:
        logger.exception(
            "Could not load support conversation for resolved ticket_id=%s",
            ticket_id,
        )
        raise HistoricalResolutionError(
            "The support conversation could not be loaded."
        ) from exc

    transcript: list[tuple[str, str]] = []
    initial_message_counts: Counter[str] = Counter()
    root_cause_candidates: list[str] = []
    for conversation in conversations:
        context = conversation.context
        if not isinstance(context, dict):
            continue
        history = context.get("conversation_history")
        if isinstance(history, list):
            for item in history:
                if not isinstance(item, dict):
                    continue
                role = item.get("role")
                content = item.get("content")
                if role not in {"user", "assistant"} or not isinstance(content, str):
                    continue
                cleaned = content.strip()
                if cleaned:
                    transcript.append((role, cleaned))
                    initial_message_counts[cleaned] += 1

        troubleshooting = context.get("troubleshooting")
        if isinstance(troubleshooting, dict):
            likely_cause = troubleshooting.get("likely_cause")
            if isinstance(likely_cause, str) and likely_cause.strip():
                root_cause_candidates.append(likely_cause.strip())

    agent_resolutions: list[str] = []
    for message in stored_messages:
        content = message.message.strip()
        if not content or message.sender_type == "system":
            continue
        if initial_message_counts[content]:
            initial_message_counts[content] -= 1
            continue
        if message.sender_type == "user":
            transcript.append(("user", content))
        elif message.sender_type == "agent":
            transcript.append(("agent", content))
            agent_resolutions.append(content)

    return transcript, root_cause_candidates, agent_resolutions


def _truncate(value: str, limit: int = 4000) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 3].rstrip() + "..."


def _build_resolution_record(
    ticket: Ticket,
    transcript: list[tuple[str, str]],
    root_cause_candidates: list[str],
    agent_resolutions: list[str],
) -> tuple[str, dict[str, str]]:
    issue_summary = _truncate(ticket.title, 1000)
    if ticket.description.strip() and ticket.description.strip() != ticket.title.strip():
        issue_summary = _truncate(
            f"{ticket.title.strip()}: {ticket.description.strip()}",
            2000,
        )

    root_cause = (
        _truncate(root_cause_candidates[0])
        if root_cause_candidates
        else _truncate(agent_resolutions[0])
        if agent_resolutions
        else "Not recorded."
    )
    if ticket.resolution and ticket.resolution.strip():
        final_resolution = _truncate(ticket.resolution)
    elif agent_resolutions:
        final_resolution = _truncate(agent_resolutions[-1])
    else:
        final_resolution = "Not recorded."
    conversation_summary = _truncate(
        "\n".join(
            f"{'User' if role == 'user' else 'DeskAI' if role == 'assistant' else 'Human Agent'}: "
            f"{content}"
            for role, content in transcript
        )
        or "No Human Support conversation was recorded."
    )
    resolution_summary = _truncate(
        f"Issue: {issue_summary}\n"
        f"Root cause: {root_cause}\n"
        f"Human Support conversation: {conversation_summary}\n"
        f"Final resolution: {final_resolution}",
        4000,
    )
    content = "\n".join(
        (
            f"Issue Summary: {issue_summary}",
            f"Category: {ticket.category}",
            f"Priority: {ticket.priority}",
            f"Root Cause: {root_cause}",
            f"Final Resolution: {final_resolution}",
            f"Human Support Conversation Summary: {conversation_summary}",
            f"ServiceNow Incident Number: "
            f"{ticket.servicenow_incident_number or 'Not available'}",
            f"DeskAI Ticket Number: {ticket.ticket_number or ticket.ticket_id}",
        )
    )
    metadata = {
        "issue_summary": issue_summary,
        "category": ticket.category,
        "priority": ticket.priority,
        "root_cause": root_cause,
        "final_resolution": final_resolution,
        "resolution_summary": resolution_summary,
        "conversation_summary": conversation_summary,
        "servicenow_incident_number": ticket.servicenow_incident_number or "",
        "deskai_ticket_number": ticket.ticket_number or ticket.ticket_id,
        "status": ticket.status,
    }
    return content, metadata


def index_resolved_ticket(ticket: Ticket) -> None:
    if ticket.status not in RESOLVED_STATUSES:
        raise ValueError("Only Resolved or Closed tickets can be indexed.")

    transcript, root_cause_candidates, agent_resolutions = _load_conversation_data(
        ticket.ticket_id
    )
    content, metadata = _build_resolution_record(
        ticket,
        transcript,
        root_cause_candidates,
        agent_resolutions,
    )
    try:
        embeddings = EmbeddingService().get_model().embed_documents([content])
        collection = _get_collection()
        collection.upsert(
            ids=[ticket.ticket_id],
            embeddings=embeddings,
            documents=[content],
            metadatas=[metadata],
        )
        stored = collection.get(
            ids=[ticket.ticket_id],
            include=["documents", "metadatas", "embeddings"],
        )
        stored_ids = stored.get("ids", [])
        if ticket.ticket_id not in stored_ids:
            raise HistoricalResolutionError(
                "The resolved ticket was not found after indexing."
            )
        stored_index = stored_ids.index(ticket.ticket_id)
        stored_documents = stored.get("documents") or []
        stored_metadatas = stored.get("metadatas") or []
        stored_embeddings = stored.get("embeddings")
        if (
            stored_index >= len(stored_documents)
            or stored_documents[stored_index] != content
            or stored_index >= len(stored_metadatas)
            or stored_metadatas[stored_index] != metadata
            or stored_embeddings is None
            or stored_index >= len(stored_embeddings)
            or len(stored_embeddings[stored_index]) != len(embeddings[0])
        ):
            raise HistoricalResolutionError(
                "The resolved ticket record could not be verified after indexing."
            )
    except HistoricalResolutionError:
        raise
    except VectorStoreError as exc:
        logger.exception(
            "Could not load embeddings for resolved ticket_id=%s",
            ticket.ticket_id,
        )
        raise HistoricalResolutionError(
            "The resolved ticket could not be indexed."
        ) from exc
    except Exception as exc:
        logger.exception(
            "Could not index resolved ticket_id=%s", ticket.ticket_id
        )
        raise HistoricalResolutionError(
            "The resolved ticket could not be indexed."
        ) from exc
    logger.info(
        "Indexed resolved ticket_id=%s ticket_number=%s",
        ticket.ticket_id,
        ticket.ticket_number,
    )


def remove_historical_resolution(ticket_id: str) -> None:
    try:
        collection = _get_collection()
        collection.delete(ids=[ticket_id])
    except HistoricalResolutionError:
        raise
    except Exception as exc:
        logger.exception(
            "Could not remove historical resolution ticket_id=%s",
            ticket_id,
        )
        raise HistoricalResolutionError(
            "The historical resolution could not be removed."
        ) from exc


def search_historical_resolutions(
    query: str,
    top_k: int = 3,
    *,
    relevance_threshold: float | None = None,
) -> list[dict[str, Any]]:
    threshold = (
        settings.RAG_RELEVANCE_THRESHOLD
        if relevance_threshold is None
        else relevance_threshold
    )
    if not 0 <= threshold <= 1:
        raise ValueError("The relevance threshold must be between 0 and 1.")
    if top_k < 1:
        raise ValueError("top_k must be at least 1.")

    try:
        collection = _get_collection()
        collection_count = collection.count()
        if collection_count == 0:
            return []
        query_embedding = EmbeddingService().get_model().embed_query(query)
        matches = collection.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, collection_count),
            include=["documents", "metadatas", "distances"],
        )
    except HistoricalResolutionError:
        raise
    except VectorStoreError as exc:
        logger.exception("Historical resolution embeddings are unavailable")
        raise HistoricalResolutionError(
            "Historical resolution search is unavailable."
        ) from exc
    except Exception as exc:
        logger.exception("Historical resolution search failed")
        raise HistoricalResolutionError(
            "Historical resolution search is unavailable."
        ) from exc

    results: list[dict[str, Any]] = []
    ids = matches.get("ids", [[]])[0]
    documents = matches.get("documents", [[]])[0]
    metadatas = matches.get("metadatas", [[]])[0]
    distances = matches.get("distances", [[]])[0]
    for document_id, document, metadata, distance in zip(
        ids,
        documents,
        metadatas,
        distances,
        strict=False,
    ):
        if not isinstance(metadata, dict):
            continue
        if metadata.get("status") not in RESOLVED_STATUSES:
            continue
        score = 1.0 - float(distance)
        if score < threshold:
            continue
        results.append(
            {
                "id": document_id,
                "content": document or "",
                "metadata": metadata,
                "score": score,
            }
        )
    return results


def format_historical_resolution_notice(
    results: list[dict[str, Any]],
) -> str:
    if not results:
        return ""

    lines = ["Similar historical incident found."]
    for result in results:
        metadata = result.get("metadata", {})
        if not isinstance(metadata, dict):
            continue
        resolution_summary = (
            metadata.get("resolution_summary")
            or result.get("content", "Not recorded.")
        )
        lines.extend(
            (
                f"Previous issue: {metadata.get('issue_summary', 'Not recorded.')}",
                f"Resolution summary: {resolution_summary}",
            )
        )
    return "\n".join(lines)
