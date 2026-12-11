import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.database import Base
from app.database.models import HumanChatMessageRecord, HumanConversationRecord
from app.models.ticket import Ticket
from app.services.historical_resolution_service import (
    HistoricalResolutionError,
    _extract_fallback_resolution,
    _load_conversation_data,
    index_resolved_ticket,
    reindex_historical_resolutions,
    search_historical_resolutions,
)


class HistoricalResolutionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        now = datetime.now(timezone.utc)
        self.ticket = Ticket(
            ticket_id="INC-10001",
            ticket_type="incident",
            ticket_number="INC-10001",
            servicenow_incident_number="INC0010001",
            servicenow_sys_id="a" * 32,
            servicenow_integration_status="created",
            title="VPN authentication failure",
            description="User cannot connect to VPN.",
            priority="High",
            status="Resolved",
            category="Network",
            subcategory="VPN",
            assigned_group="Network Support",
            created_at=now,
            updated_at=now,
            created_by="user",
            resolution="Reissued the expired VPN certificate.",
            impact="Single User",
            ai_recommendation=None,
            knowledge_sources=[],
            similar_incidents=[],
        )

    def test_index_stores_resolution_fields_in_dedicated_record(self) -> None:
        collection = Mock()
        embeddings = Mock()
        embeddings.embed_documents.return_value = [[0.1, 0.2, 0.3]]

        def read_back(**_kwargs):
            upsert = collection.upsert.call_args.kwargs
            return {
                "ids": upsert["ids"],
                "documents": upsert["documents"],
                "metadatas": upsert["metadatas"],
                "embeddings": upsert["embeddings"],
            }

        collection.get.side_effect = read_back
        with (
            patch(
                "app.services.historical_resolution_service._load_conversation_data",
                return_value=(
                    [
                        ("user", "VPN stopped connecting."),
                        ("agent", "The certificate had expired."),
                    ],
                    ["The certificate had expired."],
                    ["The certificate had expired."],
                ),
            ),
            patch(
                "app.services.historical_resolution_service.EmbeddingService"
            ) as embedding_service,
            patch(
                "app.services.historical_resolution_service._get_collection",
                return_value=collection,
            ),
        ):
            embedding_service.return_value.get_model.return_value = embeddings
            index_resolved_ticket(self.ticket)

        collection.upsert.assert_called_once()
        upsert = collection.upsert.call_args.kwargs
        self.assertEqual(upsert["ids"], ["INC-10001"])
        self.assertEqual(upsert["metadatas"][0]["category"], "Network")
        self.assertEqual(
            upsert["metadatas"][0]["final_resolution"],
            "Reissued the expired VPN certificate.",
        )
        self.assertEqual(
            upsert["metadatas"][0]["servicenow_incident_number"],
            "INC0010001",
        )
        self.assertIn("Human Support Conversation Summary", upsert["documents"][0])
        collection.get.assert_called_once_with(
            ids=["INC-10001"],
            include=["documents", "metadatas", "embeddings"],
        )

    def test_index_fails_when_chroma_does_not_confirm_stored_embedding(self) -> None:
        collection = Mock()
        collection.get.return_value = {
            "ids": [],
            "documents": [],
            "metadatas": [],
            "embeddings": [],
        }
        embeddings = Mock()
        embeddings.embed_documents.return_value = [[0.1, 0.2, 0.3]]
        with (
            patch(
                "app.services.historical_resolution_service._load_conversation_data",
                return_value=([], [], []),
            ),
            patch(
                "app.services.historical_resolution_service.EmbeddingService"
            ) as embedding_service,
            patch(
                "app.services.historical_resolution_service._get_collection",
                return_value=collection,
            ),
        ):
            embedding_service.return_value.get_model.return_value = embeddings
            with self.assertRaisesRegex(
                HistoricalResolutionError,
                "not found after indexing",
            ):
                index_resolved_ticket(self.ticket)

    def test_resolution_extractor_uses_actions_and_confirms_outcome(self) -> None:
        transcript = [
            ("user", "Outlook is not receiving emails."),
            ("assistant", "Try reconnecting Outlook."),
            ("user", "Still not working."),
            ("agent", "Mailbox authentication had expired."),
            ("agent", "I rebuilt the Outlook profile and refreshed authentication."),
            ("user", "Issue fixed."),
            ("agent", "ok thank youuu"),
        ]
        root_cause, final_resolution, outcome = _extract_fallback_resolution(
            self.ticket.model_copy(update={"resolution": None}),
            transcript,
            [],
            [message for role, message in transcript if role == "agent"],
        )

        self.assertIn("expired", root_cause.lower())
        self.assertIn("rebuilt", final_resolution.lower())
        self.assertNotIn("thank", final_resolution.lower())
        self.assertEqual(outcome, "Issue resolved successfully.")

    def test_legacy_reindex_infers_subcategory_and_rebuilds_embedding(self) -> None:
        collection = Mock()
        collection.get.return_value = {
            "ids": ["INC-00011"],
            "documents": [
                "Issue Summary: Corporate email not sending or receiving in Outlook"
            ],
            "metadatas": [
                {
                    "category": "Email",
                    "status": "Closed",
                    "issue_summary": "Corporate Outlook email issue",
                }
            ],
        }
        embeddings = Mock()
        embeddings.embed_documents.return_value = [[0.1] * 384]
        with (
            patch(
                "app.services.historical_resolution_service._get_collection",
                return_value=collection,
            ),
            patch(
                "app.services.historical_resolution_service.EmbeddingService"
            ) as embedding_service,
        ):
            embedding_service.return_value.get_model.return_value = embeddings
            result = reindex_historical_resolutions()

        upsert = collection.upsert.call_args.kwargs
        self.assertEqual(upsert["metadatas"][0]["subcategory"], "Outlook")
        self.assertIn("Subcategory: Outlook", upsert["documents"][0])
        self.assertEqual(result["rebuilt"], 1)

    def test_open_ticket_is_not_indexed(self) -> None:
        self.ticket.status = "Open"
        with patch(
            "app.services.historical_resolution_service._get_collection"
        ) as get_collection:
            with self.assertRaisesRegex(ValueError, "Only Resolved or Closed"):
                index_resolved_ticket(self.ticket)
        get_collection.assert_not_called()

    def test_support_transcript_keeps_ai_roles_and_adds_human_replies(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        try:
            with session_factory() as database:
                database.add(
                    HumanConversationRecord(
                        conversation_id="HUM-10001",
                        ticket_id=self.ticket.ticket_id,
                        status="Closed",
                        priority="High",
                        category="Network",
                        context={
                            "conversation_history": [
                                {"role": "user", "content": "VPN stopped working."},
                                {
                                    "role": "assistant",
                                    "content": "Try reconnecting.",
                                },
                            ],
                            "troubleshooting": {
                                "likely_cause": "The VPN certificate expired."
                            },
                        },
                    )
                )
                database.flush()
                database.add_all(
                    [
                        HumanChatMessageRecord(
                            conversation_id="HUM-10001",
                            sender_type="user",
                            message="VPN stopped working.",
                        ),
                        HumanChatMessageRecord(
                            conversation_id="HUM-10001",
                            sender_type="agent",
                            message="Try reconnecting.",
                        ),
                        HumanChatMessageRecord(
                            conversation_id="HUM-10001",
                            sender_type="agent",
                            message="I reissued the expired certificate.",
                        ),
                    ]
                )
                database.commit()

            with patch(
                "app.services.historical_resolution_service.SessionLocal",
                session_factory,
            ):
                transcript, root_causes, agent_replies = _load_conversation_data(
                    self.ticket.ticket_id
                )
        finally:
            engine.dispose()

        self.assertEqual(
            transcript,
            [
                ("user", "VPN stopped working."),
                ("assistant", "Try reconnecting."),
                ("agent", "I reissued the expired certificate."),
            ],
        )
        self.assertEqual(root_causes, ["The VPN certificate expired."])
        self.assertEqual(agent_replies, ["I reissued the expired certificate."])

    def test_search_returns_only_terminal_tickets_above_relevance_threshold(self) -> None:
        collection = Mock()
        collection.count.return_value = 2
        collection.query.return_value = {
            "ids": [["INC-10001", "INC-10002"]],
            "documents": [["Resolved VPN fix", "Open VPN fix"]],
            "metadatas": [
                [
                    {"status": "Resolved", "issue_summary": "VPN failed"},
                    {"status": "Open", "issue_summary": "VPN unavailable"},
                ]
            ],
            "distances": [[0.1, 0.1]],
        }
        embeddings = Mock()
        embeddings.embed_query.return_value = [0.1, 0.2, 0.3]
        with (
            patch(
                "app.services.historical_resolution_service.EmbeddingService"
            ) as embedding_service,
            patch(
                "app.services.historical_resolution_service._get_collection",
                return_value=collection,
            ),
        ):
            embedding_service.return_value.get_model.return_value = embeddings
            results = search_historical_resolutions("VPN not connecting")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], "INC-10001")
        self.assertGreaterEqual(results[0]["score"], 0.35)
        collection.query.assert_called_once()

    def test_search_uses_requested_relevance_threshold_and_limits_query(self) -> None:
        collection = Mock()
        collection.count.return_value = 3
        collection.query.return_value = {
            "ids": [["INC-10001", "INC-10002"]],
            "documents": [["Relevant resolution", "Weak match"]],
            "metadatas": [
                [
                    {"status": "Resolved", "issue_summary": "Outlook issue"},
                    {"status": "Closed", "issue_summary": "Unrelated issue"},
                ]
            ],
            "distances": [[0.2, 0.31]],
        }
        embeddings = Mock()
        embeddings.embed_query.return_value = [0.1, 0.2, 0.3]
        with (
            patch(
                "app.services.historical_resolution_service.EmbeddingService"
            ) as embedding_service,
            patch(
                "app.services.historical_resolution_service._get_collection",
                return_value=collection,
            ),
        ):
            embedding_service.return_value.get_model.return_value = embeddings
            results = search_historical_resolutions(
                "Outlook mail not receiving",
                top_k=5,
                relevance_threshold=0.70,
            )

        self.assertEqual([result["id"] for result in results], ["INC-10001"])
        collection.query.assert_called_once_with(
            query_embeddings=[[0.1, 0.2, 0.3]],
            n_results=3,
            include=["documents", "metadatas", "distances"],
        )


if __name__ == "__main__":
    unittest.main()
