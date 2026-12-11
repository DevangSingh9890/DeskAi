import logging
from typing import Any

from app.graphs.state import ServiceDeskState
from app.services.historical_resolution_service import (
    HistoricalResolutionError,
    search_historical_resolutions,
)

logger = logging.getLogger(__name__)


def historical_resolution_agent(state: ServiceDeskState) -> dict[str, Any]:
    logger.info("Historical Resolution Retrieval Started")
    if not state.get("run_knowledge_search", True):
        return {"historical_resolutions": []}

    try:
        classification = state.get("classification", {})
        resolutions = search_historical_resolutions(
            state["user_message"],
            category=(
                classification.get("category")
                if isinstance(classification.get("category"), str)
                else None
            ),
            subcategory=(
                classification.get("subcategory")
                if isinstance(classification.get("subcategory"), str)
                else None
            ),
            priority=(
                classification.get("priority")
                if isinstance(classification.get("priority"), str)
                else None
            ),
        )
    except HistoricalResolutionError as exc:
        logger.warning("Historical resolution retrieval skipped: %s", exc)
        return {"historical_resolutions": []}

    logger.info("Historical resolutions retrieved count=%d", len(resolutions))
    return {"historical_resolutions": resolutions}
