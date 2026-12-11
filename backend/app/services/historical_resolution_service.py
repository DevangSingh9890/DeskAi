import logging
import json
import re
from collections import Counter
from threading import Lock
from typing import Any
from datetime import datetime, timezone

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
HISTORICAL_RELEVANCE_THRESHOLD = 0.58
SIMILAR_HISTORICAL_RELEVANCE_THRESHOLD = 0.60
_collection: Any | None = None
_collection_lock = Lock()

DOMAIN_ALIASES = {
    "mail": "email mail outlook exchange mailbox",
    "email": "email mail outlook exchange mailbox",
    "mails": "email mail outlook exchange mailbox",
    "receive": "receive receiving receive-mail mail-not-arriving",
    "receiving": "receive receiving receive-mail mail-not-arriving",
    "send": "send sending cannot-send unable-send",
    "sending": "send sending cannot-send unable-send",
    "outlook": "outlook exchange office365 mailbox",
    "exchange": "exchange outlook office365 mailbox",
    "sync": "sync synchronization send-receive",
    "synchronization": "sync synchronization send-receive",
}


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


ACKNOWLEDGEMENT_PATTERN = re.compile(
    r"^(?:"
    r"hi|hello|hey|thanks?|thank you(?: so much)?|thank youuu+|"
    r"ok(?:ay)?(?: thanks?| thank you)?[.!]?|"
    r"got it|noted|sure|yes|no|great|perfect|"
    r"please|i will|will do|understood"
    r")(?:[.!]*)$",
    re.IGNORECASE,
)

ROOT_CAUSE_PATTERN = re.compile(
    r"\b(?:root cause|caused by|because of|due to|expired|corrupt(?:ed|ion)?|"
    r"authentication|certificate|permissions?|compatib(?:ility|le)|"
    r"misconfig(?:ured|uration)?|stale|offline|not sync(?:ing|hroniz(?:ed|ing))?)\b",
    re.IGNORECASE,
)

HUMAN_ACTION_PATTERN = re.compile(
    r"\b(?:rebuil(?:t|ding)|reinstall(?:ed|ing)?|reset(?:ting)?|restart(?:ed|ing)?|"
    r"reissued?|reauthenticat(?:ed|ing|ion)|refresh(?:ed|ing)?|"
    r"reconfigur(?:ed|ing)?|repair(?:ed|ing)?|removed?|updated?|"
    r"unlocked?|provision(?:ed|ing)?|cleared?|resync(?:ed|ing)?|"
    r"checked?|verified?|fixed|changed|installed)\b",
    re.IGNORECASE,
)

CONFIRMATION_PATTERN = re.compile(
    r"\b(?:issue (?:is )?(?:fixed|resolved|solved)|"
    r"(?:now )?(?:working|fixed|resolved|restored)|"
    r"(?:mail|email|outlook|vpn|system|access) is (?:working|restored)|"
    r"can (?:connect|log in|access|receive)|"
    r"sync(?:ed|hing)? successfully)\b",
    re.IGNORECASE,
)


def _is_meaningful_resolution_message(value: str) -> bool:
    cleaned = " ".join(value.strip().split())
    if not cleaned or ACKNOWLEDGEMENT_PATTERN.fullmatch(cleaned):
        return False
    if len(cleaned) < 8:
        return False
    return True


def _extract_fallback_resolution(
    ticket: Ticket,
    transcript: list[tuple[str, str]],
    root_cause_candidates: list[str],
    agent_resolutions: list[str],
) -> tuple[str, str, str]:
    issue_summary = _truncate(ticket.title, 1000)
    if ticket.description.strip() and ticket.description.strip() != ticket.title.strip():
        issue_summary = _truncate(
            f"{ticket.title.strip()}: {ticket.description.strip()}",
            2000,
        )

    root_cause = "Not recorded."
    for candidate in root_cause_candidates:
        if _is_meaningful_resolution_message(candidate):
            root_cause = _truncate(candidate)
            break

    if root_cause == "Not recorded.":
        root_messages = [
            content
            for role, content in transcript
            if role in {"agent", "assistant"}
            and ROOT_CAUSE_PATTERN.search(content)
            and _is_meaningful_resolution_message(content)
        ]
        if root_messages:
            root_cause = _truncate(root_messages[0])

    human_actions: list[str] = []
    for role, content in transcript:
        if role != "agent":
            continue
        cleaned = " ".join(content.strip().split())
        if (
            HUMAN_ACTION_PATTERN.search(cleaned)
            and _is_meaningful_resolution_message(cleaned)
        ):
            human_actions.append(cleaned)

    final_resolution = "Not recorded."
    if (
        ticket.resolution
        and _is_meaningful_resolution_message(ticket.resolution)
        and not CONFIRMATION_PATTERN.search(ticket.resolution)
    ):
        final_resolution = _truncate(ticket.resolution)
    elif human_actions:
        unique_actions = list(dict.fromkeys(human_actions))
        final_resolution = _truncate(
            "Human support "
            + "; ".join(
                action[0].lower() + action[1:] if action else action
                for action in unique_actions[-3:]
            ),
            4000,
        )

    confirmations = [
        content
        for role, content in transcript
        if role == "user"
        and CONFIRMATION_PATTERN.search(content)
        and _is_meaningful_resolution_message(content)
    ]
    outcome = (
        "Issue resolved successfully."
        if confirmations
        else f"Ticket marked {ticket.status}; final user confirmation was not recorded."
    )
    return root_cause, final_resolution, outcome


def _extract_resolution_with_llm(
    ticket: Ticket,
    transcript: list[tuple[str, str]],
    root_cause_candidates: list[str],
    agent_resolutions: list[str],
) -> tuple[str, str, str]:
    fallback = _extract_fallback_resolution(
        ticket,
        transcript,
        root_cause_candidates,
        agent_resolutions,
    )
    if not transcript:
        return fallback

    try:
        from app.services.groq_service import generate_json_response

        prompt = """You are an enterprise Human Support resolution analyst.
Analyze the full supplied conversation and extract the actual resolution.
Ignore greetings, acknowledgements, thank-you messages, small talk, status
updates, and repeated troubleshooting suggestions that were not performed.
Use only evidence present in the conversation. Do not claim an action occurred
unless a Human Agent or the ticket resolution explicitly says it occurred.
Return JSON with exactly: root_cause, final_resolution, outcome.
- root_cause: concise verified cause, or "Not recorded."
- final_resolution: concise factual actions performed to resolve the issue,
  or "Not recorded."
- outcome: "Issue resolved successfully." only when user confirmation or an
  explicit resolved/closed outcome supports it; otherwise provide a factual
  status summary."""
        conversation = "\n".join(
            f"{'User' if role == 'user' else 'DeskAI' if role == 'assistant' else 'Human Agent'}: {content}"
            for role, content in transcript
        )
        extracted = json.loads(
            generate_json_response(
                prompt,
                json.dumps(
                    {
                        "ticket": {
                            "title": ticket.title,
                            "description": ticket.description,
                            "category": ticket.category,
                            "subcategory": ticket.subcategory,
                            "status": ticket.status,
                            "ticket_resolution": ticket.resolution,
                        },
                        "likely_causes": root_cause_candidates,
                        "conversation": conversation,
                    },
                    ensure_ascii=False,
                ),
            )
        )
        if not isinstance(extracted, dict):
            return fallback

        root_cause = (
            str(extracted.get("root_cause", "")).strip()
            or fallback[0]
        )
        final_resolution = (
            str(extracted.get("final_resolution", "")).strip()
            or fallback[1]
        )
        outcome = str(extracted.get("outcome", "")).strip() or fallback[2]

        if ACKNOWLEDGEMENT_PATTERN.fullmatch(root_cause):
            root_cause = fallback[0]
        if not _is_meaningful_resolution_message(final_resolution):
            final_resolution = fallback[1]
        if ACKNOWLEDGEMENT_PATTERN.fullmatch(outcome):
            outcome = fallback[2]
        return (
            _truncate(root_cause),
            _truncate(final_resolution),
            _truncate(outcome),
        )
    except Exception:
        logger.exception(
            "LLM resolution extraction failed; using deterministic fallback "
            "ticket_id=%s",
            ticket.ticket_id,
        )
        return fallback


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

    root_cause, final_resolution, outcome = _extract_resolution_with_llm(
        ticket,
        transcript,
        root_cause_candidates,
        agent_resolutions,
    )
    conversation_summary = _truncate(
        "\n".join(
            f"{'User' if role == 'user' else 'DeskAI' if role == 'assistant' else 'Human Agent'}: {content}"
            for role, content in transcript
        )
        or "No Human Support conversation was recorded."
    )
    resolution_summary = _truncate(
        f"Issue: {issue_summary}\n"
        f"Root cause: {root_cause}\n"
        f"Human Support conversation: {conversation_summary}\n"
        f"Final resolution: {final_resolution}\n"
        f"Outcome: {outcome}",
        4000,
    )
    content = "\n".join(
        (
            f"Issue Summary: {issue_summary}",
            f"Category: {ticket.category}",
            f"Priority: {ticket.priority}",
            f"Root Cause: {root_cause}",
            f"Final Resolution: {final_resolution}",
            f"Outcome: {outcome}",
            f"Human Support Conversation Summary: {conversation_summary}",
            f"ServiceNow Incident Number: "
            f"{ticket.servicenow_incident_number or 'Not available'}",
            f"DeskAI Ticket Number: {ticket.ticket_number or ticket.ticket_id}",
        )
    )
    metadata = {
        "issue_summary": issue_summary,
        "category": ticket.category,
        "subcategory": ticket.subcategory,
        "priority": ticket.priority,
        "root_cause": root_cause,
        "final_resolution": final_resolution,
        "outcome": outcome,
        "resolution_summary": resolution_summary,
        "conversation_summary": conversation_summary,
        "servicenow_incident_number": ticket.servicenow_incident_number or "",
        "deskai_ticket_number": ticket.ticket_number or ticket.ticket_id,
        "status": ticket.status,
        "created_at": ticket.created_at.isoformat(),
        "resolution_date": ticket.updated_at.isoformat(),
        "embedding_status": "embedded",
        "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
        "usage_count": 0,
        "average_confidence": 0.0,
        "last_retrieved_at": "",
        "retrieval_history": "[]",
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


def _infer_subcategory(metadata: dict[str, Any], document: str) -> str:
    text = _normalized_text(
        " ".join(
            (
                str(metadata.get("issue_summary") or ""),
                str(metadata.get("resolution_summary") or ""),
                document,
            )
        )
    )
    category = _normalized_text(metadata.get("category"))
    if category == "software":
        return "Software"
    patterns = (
        ("Outlook", ("outlook", "exchange", "office365")),
        ("Email", ("email", "mailbox", "smtp", "mail")),
        ("VPN", ("vpn", "certificate", "network tunnel")),
        ("Password", ("password", "reset password", "login")),
        ("Laptop", ("laptop", "touchpad", "keyboard")),
        ("Software", ("software", "installation", "installer", "application")),
        ("Display", ("display", "monitor", "screen")),
        ("Network", ("network", "wifi", "ethernet")),
    )
    for subcategory, keywords in patterns:
        if any(keyword in text for keyword in keywords):
            if subcategory == "Email" and "outlook" not in text:
                continue
            if subcategory == "Outlook" and not any(
                keyword in text
                for keyword in ("outlook", "exchange", "office365")
            ):
                continue
            if subcategory == "Software" and category not in {"", "software"}:
                continue
            return subcategory
    return str(metadata.get("subcategory") or "").strip()


def reindex_historical_resolutions() -> dict[str, int]:
    try:
        collection = _get_collection()
        stored = collection.get(
            include=["documents", "metadatas", "embeddings"],
        )
        ids = stored.get("ids") or []
        documents = stored.get("documents") or []
        metadatas = stored.get("metadatas") or []
        model = EmbeddingService().get_model()
    except Exception as exc:
        logger.exception("Could not prepare legacy historical resolution migration")
        raise HistoricalResolutionError(
            "Historical resolutions could not be reindexed."
        ) from exc

    migrated = 0
    rebuilt = 0
    for index, ticket_id in enumerate(ids):
        if index >= len(documents) or index >= len(metadatas):
            continue
        document = documents[index]
        metadata = metadatas[index]
        if not isinstance(document, str) or not isinstance(metadata, dict):
            continue
        updated = dict(metadata)
        existing_subcategory = str(updated.get("subcategory") or "").strip()
        inferred_subcategory = _infer_subcategory(updated, document)
        if inferred_subcategory and inferred_subcategory != existing_subcategory:
            updated["subcategory"] = inferred_subcategory
            updated["metadata_enhanced"] = True
            migrated += 1

        updated.setdefault("embedding_status", "embedded")
        updated.setdefault(
            "embedding_model",
            "sentence-transformers/all-MiniLM-L6-v2",
        )

        subcategory = str(updated.get("subcategory") or "").strip()
        enhanced_document = document
        subcategory_marker = f"\nSubcategory: {subcategory}" if subcategory else ""
        if subcategory_marker and subcategory_marker not in document:
            enhanced_document = f"{document.rstrip()}{subcategory_marker}"
        try:
            embeddings = model.embed_documents([enhanced_document])
            collection.upsert(
                ids=[str(ticket_id)],
                embeddings=embeddings,
                documents=[enhanced_document],
                metadatas=[updated],
            )
            rebuilt += 1
        except Exception:
            logger.exception(
                "Could not reindex legacy historical resolution id=%s",
                ticket_id,
            )

    logger.info(
        "Historical resolution reindex complete migrated=%d rebuilt=%d",
        migrated,
        rebuilt,
    )
    return {
        "migrated": migrated,
        "rebuilt": rebuilt,
        "total": len(ids),
    }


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


def _normalized_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.lower().replace("-", " ").replace("_", " ").split())


def _lexical_overlap(query: str, document: str) -> float:
    def expanded_tokens(value: str) -> set[str]:
        normalized = _normalized_text(value)
        tokens = {
            token for token in normalized.split()
            if len(token) >= 3
        }
        expanded = set(tokens)
        for token in tokens:
            aliases = DOMAIN_ALIASES.get(token)
            if aliases:
                expanded.update(aliases.split())
        return expanded

    query_tokens = expanded_tokens(query)
    document_tokens = expanded_tokens(document)
    if not query_tokens or not document_tokens:
        return 0.0
    return len(query_tokens & document_tokens) / len(query_tokens | document_tokens)


def _metadata_match(
    actual: Any,
    expected: str | None,
) -> float:
    if not expected:
        return 0.0
    actual_text = _normalized_text(actual)
    expected_text = _normalized_text(expected)
    if not actual_text:
        return 0.0
    if actual_text == expected_text:
        return 1.0
    if actual_text in expected_text or expected_text in actual_text:
        return 0.75
    return 0.0


def _confidence_label(confidence: float) -> str:
    if confidence >= 0.85:
        return "High"
    if confidence >= 0.72:
        return "Medium"
    return "Low"


def _record_usage(ticket_id: str, confidence: float) -> None:
    try:
        collection = _get_collection()
        stored = collection.get(ids=[ticket_id], include=["metadatas"])
        ids = stored.get("ids", [])
        if not isinstance(ids, list):
            return
        metadatas = stored.get("metadatas") or []
        if ticket_id not in ids:
            return
        index = ids.index(ticket_id)
        if index >= len(metadatas) or not isinstance(metadatas[index], dict):
            return
        metadata = dict(metadatas[index])
        usage_count = int(metadata.get("usage_count") or 0)
        previous_average = float(metadata.get("average_confidence") or 0.0)
        average_confidence = (
            (previous_average * usage_count + confidence) / (usage_count + 1)
        )
        now = datetime.now(timezone.utc).isoformat()
        try:
            history = json.loads(str(metadata.get("retrieval_history") or "[]"))
            if not isinstance(history, list):
                history = []
        except (TypeError, json.JSONDecodeError):
            history = []
        history.append(
            {
                "retrieved_at": now,
                "confidence": round(confidence, 4),
            }
        )
        metadata.update(
            {
                "usage_count": usage_count + 1,
                "average_confidence": round(average_confidence, 4),
                "last_retrieved_at": now,
                "retrieval_history": json.dumps(history[-20:]),
            }
        )
        collection.update(ids=[ticket_id], metadatas=[metadata])
    except Exception:
        logger.exception(
            "Could not update historical resolution usage ticket_id=%s",
            ticket_id,
        )


def search_historical_resolutions(
    query: str,
    top_k: int = 3,
    *,
    relevance_threshold: float | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    priority: str | None = None,
) -> list[dict[str, Any]]:
    threshold = (
        relevance_threshold
        if relevance_threshold is not None
        else HISTORICAL_RELEVANCE_THRESHOLD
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
            n_results=min(max(top_k * 4, 12), collection_count),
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

    candidates: list[dict[str, Any]] = []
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

        category_match = _metadata_match(metadata.get("category"), category)
        subcategory_match = _metadata_match(metadata.get("subcategory"), subcategory)
        priority_match = _metadata_match(metadata.get("priority"), priority)
        lexical_match = _lexical_overlap(query, str(document or ""))

        confidence = max(
            0.0,
            min(
                1.0,
                score
                + category_match * 0.06
                + subcategory_match * 0.04
                + priority_match * 0.02
                + lexical_match * 0.08,
            ),
        )
        confidence = max(0.0, min(1.0, confidence))

        match_reasons: list[str] = []
        if category_match == 1.0:
            match_reasons.append("category match")
        elif category_match == 0.75:
            match_reasons.append("related category")
        if subcategory_match == 1.0:
            match_reasons.append("subcategory match")
        if priority_match == 1.0:
            match_reasons.append("priority match")
        if lexical_match >= 0.12:
            match_reasons.append("semantic domain terms")
        elif lexical_match >= 0.05:
            match_reasons.append("related terminology")

        if score < threshold or confidence < threshold:
            continue
        candidates.append(
            {
                "id": document_id,
                "content": document or "",
                "metadata": metadata,
                "score": score,
                "confidence": confidence,
                "confidence_label": _confidence_label(confidence),
                "ranking_score": confidence,
                "match_reasons": match_reasons,
            }
        )

    candidates.sort(
        key=lambda item: (
            item["confidence"],
            item["score"],
            int(item["metadata"].get("usage_count") or 0),
        ),
        reverse=True,
    )
    results = candidates[:top_k]
    for result in results:
        _record_usage(str(result["id"]), float(result["confidence"]))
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
        confidence = float(result.get("confidence") or result.get("score") or 0.0)
        confidence_label = result.get("confidence_label") or _confidence_label(confidence)
        lines.extend(
            (
                f"Previous issue: {metadata.get('issue_summary', 'Not recorded.')}",
                f"Resolution summary: {resolution_summary}",
                f"Confidence: {round(confidence * 100):d}% ({confidence_label})",
            )
        )
    return "\n".join(lines)
