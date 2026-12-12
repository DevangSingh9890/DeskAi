import logging
from typing import Any

from app.graphs.state import ServiceDeskState
from app.services.rag_service import search_knowledge

logger = logging.getLogger(__name__)


def knowledge_agent(state: ServiceDeskState) -> dict[str, Any]:
    logger.info("Knowledge Agent Started")
    if not state.get("run_knowledge_search", True):
        return {"knowledge": {"chunks": [], "sources": [], "citations": []}}

    chunks = search_knowledge(state["user_message"], top_k=4)
    citations: list[dict[str, Any]] = []
    sources: list[str] = []
    for chunk in chunks:
        metadata = chunk.get("metadata", {})
        filename = metadata.get("filename")
        document_id = metadata.get("document_id")
        if not isinstance(filename, str) or not filename:
            continue
        if filename not in sources:
            sources.append(filename)
        if isinstance(document_id, str) and document_id:
            citation = {
                "document_id": document_id,
                "filename": filename,
                "page": metadata.get("page"),
            }
            if citation not in citations:
                citations.append(citation)
    return {
        "knowledge": {
            "chunks": chunks,
            "sources": sources,
            "citations": citations,
        }
    }
