from __future__ import annotations

from time import perf_counter
from typing import Any

from app.services import rag_service as core


def ingestion_pipeline(document_id: str, *, force: bool = False) -> None:
    """Run the existing ingestion lifecycle for a saved and validated document."""
    if core._defer_ingestion_while_warming(document_id, force=force):
        return
    try:
        document = core.get_document(document_id)
        core.ingest_document(document, force=force)
    except core.DocumentNotFoundError:
        core.logger.warning("Queued document no longer exists: id=%s", document_id)
    except core.IngestionStageError:
        core.logger.error("Indexing failed id=%s", document_id)
    except Exception as exc:
        core.logger.exception("Unexpected indexing failure id=%s", document_id)
        try:
            core.update_document_ingestion(
                document_id,
                "Failed",
                processing_stage="indexing",
                processing_error=str(exc).strip() or type(exc).__name__,
            )
        except core.DocumentStorageError:
            core.logger.exception(
                "Could not persist indexing failure status id=%s", document_id
            )


def retrieval_pipeline(query: str, top_k: int = 4) -> list[dict[str, Any]]:
    """Embed a query, retrieve top-k matches, and apply existing score filtering."""
    retrieval_started = perf_counter()
    try:
        embeddings = core._get_embeddings()
        embedding_started = perf_counter()
        try:
            embedding = embeddings.embed_query(query)
        finally:
            core.logger.info(
                "Embedding: %.3fs operation=query",
                perf_counter() - embedding_started,
            )
        store = core._get_store()
        chroma_search_started = perf_counter()
        try:
            matches = store.similarity_search_by_vector_with_relevance_scores(
                embedding=embedding,
                k=top_k,
            )
        finally:
            core.logger.info(
                "Chroma retrieval time: %.3f seconds",
                perf_counter() - chroma_search_started,
            )
    except core.VectorStoreError:
        raise
    except Exception as exc:
        core.logger.exception("Semantic search failed")
        raise core.VectorStoreError("Semantic search is unavailable.") from exc
    finally:
        core.logger.info(
            "Retrieval duration seconds=%.3f", perf_counter() - retrieval_started
        )

    return [
        {
            "content": document.page_content,
            "metadata": {
                key: document.metadata[key]
                for key in ("filename", "document_id", "chunk_id")
                if key in document.metadata
            },
            "score": float(score),
        }
        for document, score in matches
        if score >= core.settings.RAG_RELEVANCE_THRESHOLD
    ]


def build_retrieval_context(results: list[dict[str, Any]]) -> str:
    """Format retrieved results exactly as the chat endpoint has historically done."""
    return "\n\n".join(
        f"Source document: {result['metadata'].get('filename', 'Unknown')}\n"
        f"Content: {result['content']}"
        for result in results
    )
