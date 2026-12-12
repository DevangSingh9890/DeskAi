import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.database import Base
from app.database.models import TicketRecord
from app.database.session import get_db
from app.main import app
from app.services.historical_resolution_service import HistoricalResolutionError


class HumanHandoffRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_sqlite_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            expire_on_commit=False,
        )
        Base.metadata.create_all(bind=self.engine)

        def override_get_db():
            database = self.session_factory()
            try:
                yield database
            finally:
                database.close()

        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.engine.dispose()

    def create_request(self) -> dict:
        return {
            "messages": [
                {
                    "role": "user",
                    "content": "VPN login fails",
                    "timestamp": "2026-11-21T08:00:00Z",
                },
                {
                    "role": "assistant",
                    "content": "I could not find a matching knowledge article.",
                    "metadata": {
                        "agent_response": {
                            "classification": {"category": "Network"},
                            "knowledge_sources": [],
                        }
                    },
                },
            ],
            "context": {
                "classification": {"category": "Network"},
                "knowledge_sources": [],
                "ticket_data": {"priority": "High"},
            },
            "priority": "High",
            "category": "Network",
        }

    def create_linked_ticket(self) -> None:
        with self.session_factory() as database:
            database.add(
                TicketRecord(
                    ticket_id="INC-00042",
                    ticket_type="incident",
                    ticket_number="INC-00042",
                    title="VPN login fails",
                    description="VPN login fails",
                    category="Network",
                    subcategory="VPN",
                    priority="High",
                    status="Open",
                    assigned_group="Network Support",
                    created_by="user",
                    servicenow_incident_number="INC0010042",
                    servicenow_sys_id="a" * 32,
                    servicenow_integration_status="created",
                )
            )
            database.commit()

    def test_create_request_persists_transcript_and_context(self) -> None:
        response = self.client.post(
            "/api/handoff/request",
            json=self.create_request(),
        )

        self.assertEqual(response.status_code, 201)
        conversation = response.json()
        self.assertRegex(conversation["conversation_id"], r"^HUM-[A-F0-9]{8}$")
        self.assertEqual(conversation["status"], "Pending")
        self.assertEqual(conversation["context"]["ticket_data"]["priority"], "High")
        detail = self.client.get(
            f"/api/handoff/{conversation['conversation_id']}/messages"
        )
        self.assertEqual(
            [message["sender_type"] for message in detail.json()["messages"]],
            ["user", "agent", "system"],
        )
        self.assertIn(
            "agent_response",
            detail.json()["conversation"]["context"]["conversation_history"][1][
                "metadata"
            ],
        )

    def test_accept_poll_send_and_resolve_workflow(self) -> None:
        created = self.client.post(
            "/api/handoff/request",
            json=self.create_request(),
        ).json()
        conversation_id = created["conversation_id"]

        accepted = self.client.post(
            f"/api/handoff/{conversation_id}/accept",
            json={"agent_name": "Alex"},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["status"], "In Progress")
        self.assertEqual(accepted.json()["assigned_agent"], "Alex")

        sent = self.client.post(
            f"/api/handoff/{conversation_id}/messages",
            json={"sender_type": "agent", "message": "I can help with VPN access."},
        )
        self.assertEqual(sent.status_code, 201)
        self.assertEqual(sent.json()["sender_type"], "agent")

        queue = self.client.get("/api/handoff/requests?status=In%20Progress")
        self.assertEqual(len(queue.json()), 1)
        self.assertEqual(queue.json()[0]["conversation_id"], conversation_id)
        self.assertNotIn("context", queue.json()[0])

        resolved = self.client.post(f"/api/handoff/{conversation_id}/resolve")
        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(resolved.json()["status"], "Closed")
        self.assertEqual(
            self.client.get(f"/api/handoff/{conversation_id}/status").json()[
                "status"
            ],
            "Closed",
        )
        closed_queue = self.client.get("/api/handoff/requests?status=Closed")
        self.assertEqual(len(closed_queue.json()), 1)
        self.assertEqual(
            len(
                self.client.get(
                    f"/api/handoff/{conversation_id}/messages"
                ).json()["messages"]
            ),
            6,
        )
        self.assertEqual(
            self.client.post(
                f"/api/handoff/{conversation_id}/messages",
                json={"sender_type": "agent", "message": "More help"},
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(f"/api/handoff/{conversation_id}/accept").status_code,
            409,
        )

    def test_closed_conversation_history_is_readable_and_includes_resolution_time(self) -> None:
        created = self.client.post(
            "/api/handoff/request",
            json=self.create_request(),
        ).json()
        conversation_id = created["conversation_id"]
        self.client.post(f"/api/handoff/{conversation_id}/accept")
        self.client.post(f"/api/handoff/{conversation_id}/resolve")

        response = self.client.get(
            "/api/handoff/history",
            params=[("conversation_ids", conversation_id)],
        )

        self.assertEqual(response.status_code, 200)
        history = response.json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["conversation"]["status"], "Closed")
        self.assertIsNotNone(history[0]["resolved_at"])
        self.assertIn(
            "This human support conversation was resolved and closed.",
            [message["message"] for message in history[0]["messages"]],
        )
        self.assertEqual(
            self.client.post(
                f"/api/handoff/{conversation_id}/messages",
                json={"sender_type": "user", "message": "Can I continue?"},
            ).status_code,
            409,
        )

    def test_websocket_publishes_messages_to_connected_user_and_agent(self) -> None:
        created = self.client.post(
            "/api/handoff/request",
            json=self.create_request(),
        ).json()
        conversation_id = created["conversation_id"]
        self.client.post(f"/api/handoff/{conversation_id}/accept")

        with self.client.websocket_connect(
            f"/api/handoff/{conversation_id}/ws?participant=user"
        ) as websocket:
            with self.client.websocket_connect(
                f"/api/handoff/{conversation_id}/ws?participant=agent"
            ) as agent_websocket:
                user_response = self.client.post(
                    f"/api/handoff/{conversation_id}/messages",
                    json={"sender_type": "user", "message": "VPN still fails."},
                )
                self.assertEqual(user_response.status_code, 201)
                user_message_event = websocket.receive_json()
                agent_message_event = agent_websocket.receive_json()

                agent_response = self.client.post(
                    f"/api/handoff/{conversation_id}/messages",
                    json={
                        "sender_type": "agent",
                        "message": "I have refreshed the VPN profile.",
                    },
                )
                self.assertEqual(agent_response.status_code, 201)
                reply_events = [websocket.receive_json(), websocket.receive_json()]
                resolved = self.client.post(
                    f"/api/handoff/{conversation_id}/resolve"
                )
                self.assertEqual(resolved.status_code, 200)
                closed_event = websocket.receive_json()

        self.assertEqual(agent_message_event["type"], "message.created")
        self.assertEqual(
            agent_message_event["message"]["message"], "VPN still fails."
        )
        self.assertEqual(user_message_event["message"]["sender_type"], "user")
        reply_event = next(
            event for event in reply_events if event["type"] == "message.created"
        )
        self.assertEqual(reply_event["type"], "message.created")
        self.assertEqual(
            reply_event["message"]["message"],
            "I have refreshed the VPN profile.",
        )
        self.assertEqual(reply_event["message"]["sender_type"], "agent")
        self.assertEqual(closed_event["type"], "conversation.closed")
        self.assertEqual(
            closed_event["message"]["message"],
            "This human support conversation was resolved and closed.",
        )
        self.assertEqual(
            closed_event["conversation"]["status"], "Closed"
        )

    def test_handoff_transcript_messages_and_resolution_sync_to_linked_incident(self) -> None:
        self.create_linked_ticket()
        with (
            patch("app.routes.handoff.ServiceNowService") as service_factory,
            patch("app.services.ticket_service.index_resolved_ticket") as index_ticket,
        ):
            service = service_factory.return_value.__enter__.return_value
            service.update_incident.return_value = {"success": True}

            handoff_request = self.create_request()
            handoff_request["ticket_id"] = "INC-00042"
            handoff_request["context"]["ai_summary"] = (
                "VPN login remains unavailable after troubleshooting."
            )
            created = self.client.post(
                "/api/handoff/request",
                json=handoff_request,
            )
            self.assertEqual(created.status_code, 201)
            conversation_id = created.json()["conversation_id"]

            initial_notes = [
                call.kwargs["work_notes"]
                for call in service.update_incident.call_args_list
            ]
            self.assertTrue(any("[AI SUMMARY]" in note for note in initial_notes))
            self.assertTrue(any("[USER]\nVPN login fails" in note for note in initial_notes))
            self.assertTrue(
                any(
                    "[DESKAI]\nI could not find a matching knowledge article."
                    in note
                    for note in initial_notes
                )
            )

            accepted = self.client.post(
                f"/api/handoff/{conversation_id}/accept"
            )
            self.assertEqual(accepted.status_code, 200)

            sent = self.client.post(
                f"/api/handoff/{conversation_id}/messages",
                json={
                    "sender_type": "agent",
                    "message": "I checked your VPN certificate.",
                },
            )
            self.assertEqual(sent.status_code, 201)
            latest_note = service.update_incident.call_args.kwargs["work_notes"]
            self.assertTrue(
                latest_note.startswith(
                    "[HUMAN AGENT]\nI checked your VPN certificate."
                )
            )
            self.assertIn("Timestamp:", latest_note)

            user_message = self.client.post(
                f"/api/handoff/{conversation_id}/messages",
                json={
                    "sender_type": "user",
                    "message": "It's working now.",
                },
            )
            self.assertEqual(user_message.status_code, 201)
            user_note = service.update_incident.call_args.kwargs["work_notes"]
            self.assertTrue(
                user_note.startswith("[USER]\nIt's working now.")
            )

            resolved = self.client.post(
                f"/api/handoff/{conversation_id}/resolve"
            )
            self.assertEqual(resolved.status_code, 200)
            resolution_note = service.update_incident.call_args.kwargs["work_notes"]
            self.assertIn("[RESOLUTION]", resolution_note)
            self.assertIn(conversation_id, resolution_note)
            index_ticket.assert_called_once()
            self.assertEqual(index_ticket.call_args.args[0].status, "Closed")

            with self.session_factory() as database:
                ticket = database.query(TicketRecord).filter_by(
                    ticket_id="INC-00042"
                ).one()
                self.assertEqual(ticket.status, "Closed")
            messages = self.client.get(
                f"/api/handoff/{conversation_id}/messages"
            ).json()["messages"]
            self.assertTrue(
                any(
                    message["sender_type"] == "system"
                    and message["message"].startswith(
                        "Historical Resolution Saved"
                    )
                    for message in messages
                )
            )

            self.assertTrue(
                all(
                    call.args[0] == "INC0010042"
                    for call in service.update_incident.call_args_list
                )
            )
            history = self.client.get(
                "/api/handoff/history",
                params=[("conversation_ids", conversation_id)],
            ).json()[0]
            self.assertEqual(history["ticket_number"], "INC-00042")
            self.assertEqual(
                history["servicenow_incident_number"], "INC0010042"
            )

    def test_index_failure_does_not_block_resolution_or_show_success_event(self) -> None:
        self.create_linked_ticket()
        with (
            patch("app.routes.handoff.ServiceNowService") as service_factory,
            patch(
                "app.services.ticket_service.index_resolved_ticket",
                side_effect=HistoricalResolutionError("Chroma unavailable"),
            ),
        ):
            service = service_factory.return_value.__enter__.return_value
            service.update_incident.return_value = {"success": True}
            handoff_request = self.create_request()
            handoff_request["ticket_id"] = "INC-00042"
            created = self.client.post(
                "/api/handoff/request",
                json=handoff_request,
            ).json()
            conversation_id = created["conversation_id"]
            self.client.post(f"/api/handoff/{conversation_id}/accept")

            resolved = self.client.post(
                f"/api/handoff/{conversation_id}/resolve"
            )

        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(resolved.json()["status"], "Closed")
        with self.session_factory() as database:
            ticket = database.query(TicketRecord).filter_by(
                ticket_id="INC-00042"
            ).one()
            self.assertEqual(ticket.status, "Closed")
        messages = self.client.get(
            f"/api/handoff/{conversation_id}/messages"
        ).json()["messages"]
        self.assertFalse(
            any(
                message["message"].startswith("Historical Resolution Saved")
                for message in messages
            )
        )

    def test_servicenow_sync_failure_does_not_fail_handoff_creation(self) -> None:
        self.create_linked_ticket()
        with patch("app.routes.handoff.ServiceNowService") as service_factory:
            service = service_factory.return_value.__enter__.return_value
            service.update_incident.return_value = {
                "success": False,
                "error_code": "CONNECTION_ERROR",
                "error": "ServiceNow unavailable",
            }

            handoff_request = self.create_request()
            handoff_request["ticket_id"] = "INC-00042"
            response = self.client.post(
                "/api/handoff/request",
                json=handoff_request,
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "Pending")

    def test_generate_ticket_summary_returns_structured_grounded_response(self) -> None:
        created = self.client.post(
            "/api/handoff/request",
            json=self.create_request(),
        ).json()
        conversation_id = created["conversation_id"]

        groq_summary = (
            '{"issue_summary":"VPN login fails","category_and_priority":'
            '"Network / High","troubleshooting_attempted":["Credential check"],'
            '"human_agent_actions":[],"current_status":"Pending investigation",'
            '"recommended_next_action":"Review VPN authentication logs"}'
        )
        with patch(
            "app.routes.handoff.generate_json_response",
            return_value=groq_summary,
        ):
            response = self.client.post(
                f"/api/handoff/{conversation_id}/summary"
            )

        self.assertEqual(response.status_code, 200)
        summary = response.json()
        self.assertEqual(summary["issue_summary"], "VPN login fails")
        self.assertEqual(summary["troubleshooting_attempted"], ["Credential check"])
        self.assertEqual(summary["human_agent_actions"], [])

    def test_accept_uses_default_support_engineer_without_body(self) -> None:
        created = self.client.post(
            "/api/handoff/request",
            json=self.create_request(),
        ).json()

        accepted = self.client.post(
            f"/api/handoff/{created['conversation_id']}/accept"
        )

        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["assigned_agent"], "Support Engineer")
