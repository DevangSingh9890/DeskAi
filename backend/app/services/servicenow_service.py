"""ServiceNow Table API integration service."""

import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from dotenv import load_dotenv


logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(dotenv_path=_BACKEND_DIR / ".env")
load_dotenv(dotenv_path=_BACKEND_DIR.parent / ".env.local")


class ServiceNowService:
    """Central integration layer for ServiceNow incident operations."""

    def __init__(
        self,
        instance_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self.instance_url = (
            instance_url
            or os.getenv("SERVICENOW_INSTANCE_URL")
            or ""
        ).strip().rstrip("/")

        self.username = (
            username or os.getenv("SERVICENOW_USERNAME") or ""
        ).strip()
        self.password = password or os.getenv("SERVICENOW_PASSWORD") or ""

        configured_timeout = os.getenv("SERVICENOW_TIMEOUT", "").strip()
        if configured_timeout:
            try:
                timeout = float(configured_timeout)
            except ValueError:
                timeout = 30.0

        verify_value = os.getenv("SERVICENOW_VERIFY_SSL", "true").strip().lower()
        self.verify_ssl = verify_value not in {"0", "false", "no", "off"}
        self.timeout = timeout if timeout > 0 else 30.0

        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
        )
        if self.username and self.password:
            self.session.auth = (self.username, self.password)

    def authenticate(self) -> dict[str, Any]:
        """Verify that the configured credentials can access ServiceNow."""
        response = self._request(
            "GET",
            "/api/now/table/sys_user",
            params={"sysparm_limit": 1, "sysparm_fields": "sys_id,user_name"},
        )
        if not response.get("success"):
            return response
        return {
            "success": True,
            "authenticated": True,
            "status": "authenticated",
        }

    def verify_connection(self) -> dict[str, Any]:
        """Call the incident table and return connectivity and response details."""
        response = self._request(
            "GET",
            "/api/now/table/incident",
            params={
                "sysparm_limit": 1,
                "sysparm_fields": "number,short_description,state",
            },
        )
        if not response.get("success"):
            return response

        results = self._get_result(response)
        sample = results[0] if isinstance(results, list) and results else None
        return {
            "success": True,
            "http_status": response.get("status_code"),
            "sample_result": sample,
        }

    def create_incident(
        self,
        short_description: str,
        description: str,
        priority: str,
        category: str,
        caller_id: str | None = None,
    ) -> dict[str, Any]:
        """Create an incident and return its number, sys_id, and status."""
        missing = [
            name
            for name, value in (
                ("short_description", short_description),
                ("description", description),
                ("priority", priority),
                ("category", category),
            )
            if not str(value or "").strip()
        ]
        if missing:
            return self._error(
                "INVALID_REQUEST",
                f"Required fields missing: {', '.join(missing)}",
            )

        response = self._request(
            "POST",
            "/api/now/table/incident",
            json={
                "short_description": short_description,
                "description": description,
                "category": category,
                **self._priority_payload(priority),
                **({"caller_id": caller_id} if caller_id else {}),
            },
        )
        if not response.get("success"):
            return response

        result = self._get_result(response)
        if not isinstance(result, dict):
            return self._error(
                "INVALID_RESPONSE",
                "ServiceNow returned an invalid incident creation response.",
            )

        incident_number = self._display_value(result.get("number"))
        sys_id = self._display_value(result.get("sys_id"))
        if not incident_number and not sys_id:
            return self._error(
                "INVALID_RESPONSE",
                "ServiceNow incident creation did not return an incident number or sys_id.",
            )

        return {
            "success": True,
            "incident_number": incident_number,
            "sys_id": sys_id,
            "status": "created",
            "result": result,
        }

    def get_incident_status(
        self,
        incident_number_or_sys_id: str,
    ) -> dict[str, Any]:
        """Retrieve number, state, priority, and assignment group."""
        identifier = str(incident_number_or_sys_id or "").strip()
        if not identifier:
            return self._error(
                "INVALID_REQUEST",
                "An incident number or sys_id is required.",
            )

        sys_id = self._resolve_incident_sys_id(identifier)
        if sys_id is None:
            response = self._request(
                "GET",
                "/api/now/table/incident",
                params={
                    "sysparm_query": f"number={identifier}",
                    "sysparm_limit": 1,
                    "sysparm_fields": "number,state,priority,assignment_group,sys_id",
                    "sysparm_display_value": "true",
                },
            )
            if not response.get("success"):
                return response
            results = self._get_result(response)
            if not isinstance(results, list) or not results:
                return self._error(
                    "NOT_FOUND",
                    f"Incident {identifier} was not found.",
                    status_code=404,
                )
            incident = results[0]
        else:
            response = self._request(
                "GET",
                f"/api/now/table/incident/{sys_id}",
                params={
                    "sysparm_fields": "number,state,priority,assignment_group,sys_id",
                    "sysparm_display_value": "true",
                },
            )
            if not response.get("success"):
                return response
            incident = self._get_result(response)
            if not isinstance(incident, dict):
                return self._error(
                    "INVALID_RESPONSE",
                    "ServiceNow returned an invalid incident response.",
                )

        return {
            "success": True,
            "incident_number": self._display_value(incident.get("number")),
            "number": self._display_value(incident.get("number")),
            "state": self._display_value(incident.get("state")),
            "priority": self._display_value(incident.get("priority")),
            "assignment_group": self._display_value(
                incident.get("assignment_group")
            ),
            "sys_id": self._display_value(incident.get("sys_id")),
        }

    def update_incident(
        self,
        incident_number_or_sys_id: str,
        *,
        comments: str | None = None,
        work_notes: str | None = None,
        state: str | int | None = None,
        priority: str | int | None = None,
        category: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Update comments, work notes, state, priority, category, or custom fields."""
        identifier = str(incident_number_or_sys_id or "").strip()
        if not identifier:
            return self._error(
                "INVALID_REQUEST",
                "An incident number or sys_id is required.",
            )

        sys_id = self._resolve_incident_sys_id(identifier)
        if sys_id is None:
            lookup = self._request(
                "GET",
                "/api/now/table/incident",
                params={
                    "sysparm_query": f"number={identifier}",
                    "sysparm_limit": 1,
                    "sysparm_fields": "sys_id",
                },
            )
            if not lookup.get("success"):
                return lookup
            results = self._get_result(lookup)
            if not isinstance(results, list) or not results:
                return self._error(
                    "NOT_FOUND",
                    f"Incident {identifier} was not found.",
                    status_code=404,
                )
            sys_id = self._display_value(results[0].get("sys_id"))

        if not sys_id:
            return self._error(
                "INVALID_RESPONSE",
                "Could not determine the ServiceNow sys_id for the incident.",
            )

        payload: dict[str, Any] = dict(fields)
        if comments is not None:
            payload["comments"] = comments
        if work_notes is not None:
            payload["work_notes"] = work_notes
        if state is not None:
            payload["state"] = state
        if priority is not None:
            payload.update(self._priority_payload(priority))
        if category is not None:
            payload["category"] = category

        if not payload:
            return self._error(
                "INVALID_REQUEST",
                "At least one incident field must be supplied.",
            )

        response = self._request(
            "PATCH",
            f"/api/now/table/incident/{sys_id}",
            json=payload,
        )
        if not response.get("success"):
            return response

        result = self._get_result(response)
        return {
            "success": True,
            "incident_number": (
                self._display_value(result.get("number"))
                if isinstance(result, dict)
                else identifier
            ),
            "sys_id": sys_id,
            "status": "updated",
            "updated_fields": payload,
            "result": result,
        }

    def assign_incident(
        self,
        incident_number_or_sys_id: str,
        support_group: str,
    ) -> dict[str, Any]:
        """Assign an incident to a ServiceNow support group."""
        identifier = str(incident_number_or_sys_id or "").strip()
        group_name = str(support_group or "").strip()
        if not identifier:
            return self._error(
                "INVALID_REQUEST",
                "An incident number or sys_id is required.",
            )
        if not group_name:
            return self._error(
                "INVALID_REQUEST",
                "A support group name or sys_id is required.",
            )

        sys_id = self._resolve_incident_sys_id(identifier)
        if sys_id is None:
            lookup = self._request(
                "GET",
                "/api/now/table/incident",
                params={
                    "sysparm_query": f"number={identifier}",
                    "sysparm_limit": 1,
                    "sysparm_fields": "sys_id",
                },
            )
            if not lookup.get("success"):
                return lookup
            incidents = self._get_result(lookup)
            if not isinstance(incidents, list) or not incidents:
                return self._error(
                    "NOT_FOUND",
                    f"Incident {identifier} was not found.",
                    status_code=404,
                )
            sys_id = self._display_value(incidents[0].get("sys_id"))

        if not sys_id:
            return self._error(
                "INVALID_RESPONSE",
                "Could not determine the ServiceNow sys_id for the incident.",
            )

        group_sys_id = group_name
        if len(group_name) != 32:
            group_response = self._request(
                "GET",
                "/api/now/table/sys_user_group",
                params={
                    "sysparm_query": f"name={group_name}",
                    "sysparm_limit": 1,
                    "sysparm_fields": "sys_id,name",
                    "sysparm_display_value": "true",
                },
            )
            if not group_response.get("success"):
                return group_response
            groups = self._get_result(group_response)
            if not isinstance(groups, list) or not groups:
                return self._error(
                    "NOT_FOUND",
                    f"Support group '{group_name}' was not found.",
                    status_code=404,
                )
            group_sys_id = self._display_value(groups[0].get("sys_id"))

        if not group_sys_id:
            return self._error(
                "INVALID_RESPONSE",
                "Could not determine the ServiceNow sys_id for the support group.",
            )

        response = self._request(
            "PATCH",
            f"/api/now/table/incident/{sys_id}",
            json={"assignment_group": group_sys_id},
        )
        if not response.get("success"):
            return response

        return {
            "success": True,
            "incident_number": identifier,
            "sys_id": sys_id,
            "assignment_group": group_name,
            "assignment_group_sys_id": group_sys_id,
            "status": "assigned",
        }

    def get_user_details(self, identifier: str) -> dict[str, Any]:
        """Retrieve a ServiceNow user by sys_id, username, email, or name."""
        user_identifier = str(identifier or "").strip()
        if not user_identifier:
            return self._error(
                "INVALID_REQUEST",
                "A user sys_id, username, email, or name is required.",
            )

        escaped = user_identifier.replace("\\", "\\\\").replace("^", "\\^")
        if len(user_identifier) == 32:
            query = f"sys_id={escaped}"
        else:
            query = (
                f"sys_id={escaped}^ORuser_name={escaped}"
                f"^ORemail={escaped}^ORname={escaped}"
            )

        response = self._request(
            "GET",
            "/api/now/table/sys_user",
            params={
                "sysparm_query": query,
                "sysparm_limit": 1,
                "sysparm_fields": "sys_id,name,email,department",
                "sysparm_display_value": "true",
            },
        )
        if not response.get("success"):
            return response

        users = self._get_result(response)
        if not isinstance(users, list) or not users:
            return self._error(
                "NOT_FOUND",
                f"ServiceNow user '{user_identifier}' was not found.",
                status_code=404,
            )

        user = users[0]
        return {
            "success": True,
            "name": self._display_value(user.get("name")),
            "email": self._display_value(user.get("email")),
            "department": self._display_value(user.get("department")),
            "sys_id": self._display_value(user.get("sys_id")),
        }

    def search_similar_incidents(
        self,
        search_text: str,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Search incidents by short description or description text."""
        text = str(search_text or "").strip()
        if not text:
            return self._error(
                "INVALID_REQUEST",
                "Search text is required.",
            )

        safe_limit = max(1, min(int(limit), 100))
        escaped = text.replace("\\", "\\\\").replace("^", "\\^")
        response = self._request(
            "GET",
            "/api/now/table/incident",
            params={
                "sysparm_query": (
                    f"short_descriptionLIKE{escaped}^OR"
                    f"descriptionLIKE{escaped}"
                ),
                "sysparm_limit": safe_limit,
                "sysparm_fields": "number,short_description,description,state",
                "sysparm_display_value": "true",
            },
        )
        if not response.get("success"):
            return response

        incidents = self._get_result(response)
        if not isinstance(incidents, list):
            return self._error(
                "INVALID_RESPONSE",
                "ServiceNow returned an invalid incident search response.",
            )

        return {
            "success": True,
            "count": len(incidents),
            "incidents": [
                {
                    "incident_number": self._display_value(item.get("number")),
                    "number": self._display_value(item.get("number")),
                    "description": self._display_value(
                        item.get("description")
                        or item.get("short_description")
                    ),
                    "short_description": self._display_value(
                        item.get("short_description")
                    ),
                    "status": self._display_value(item.get("state")),
                    "state": self._display_value(item.get("state")),
                }
                for item in incidents
                if isinstance(item, dict)
            ],
        }

    def close(self) -> None:
        """Close the reusable HTTP session."""
        self.session.close()

    def __enter__(self) -> "ServiceNowService":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        configuration_error = self._configuration_error()
        if configuration_error:
            return configuration_error

        url = urljoin(f"{self.instance_url}/", path.lstrip("/"))
        try:
            response = self.session.request(
                method,
                url,
                params=params,
                json=json,
                timeout=self.timeout,
                verify=self.verify_ssl,
            )
        except requests.exceptions.Timeout:
            logger.warning("ServiceNow request timed out after %s seconds", self.timeout)
            return self._error(
                "TIMEOUT",
                f"ServiceNow request timed out after {self.timeout} seconds.",
            )
        except requests.exceptions.ConnectionError as exc:
            logger.error("Could not connect to the ServiceNow instance")
            return self._error(
                "CONNECTION_ERROR",
                "Could not connect to ServiceNow.",
                details=str(exc),
            )
        except requests.exceptions.RequestException as exc:
            logger.error("ServiceNow HTTP request failed: %s", exc)
            return self._error(
                "REQUEST_ERROR",
                "The ServiceNow HTTP request failed.",
                details=str(exc),
            )

        status_code = getattr(response, "status_code", 0)
        try:
            payload = response.json()
        except (ValueError, requests.exceptions.JSONDecodeError):
            if 200 <= status_code < 300:
                logger.error("ServiceNow returned invalid JSON with HTTP %s", status_code)
                return self._error(
                    "INVALID_RESPONSE",
                    "ServiceNow returned a successful response that was not valid JSON.",
                    status_code=status_code,
                )
            payload = {}

        if status_code == 401:
            logger.error("ServiceNow authentication failed with HTTP 401")
            return self._error(
                "AUTHENTICATION_FAILED",
                "ServiceNow authentication failed. Check the configured username and password.",
                status_code=status_code,
                details=self._extract_servicenow_error(payload),
            )
        if status_code == 403:
            logger.error("ServiceNow authorization failed with HTTP 403")
            return self._error(
                "AUTHORIZATION_FAILED",
                "The ServiceNow account is not authorized for this operation.",
                status_code=status_code,
                details=self._extract_servicenow_error(payload),
            )
        if not 200 <= status_code < 300:
            logger.error("ServiceNow API failed with HTTP %s", status_code)
            return self._error(
                "SERVICENOW_API_ERROR",
                f"ServiceNow API request failed with HTTP {status_code}.",
                status_code=status_code,
                details=self._extract_servicenow_error(payload),
            )
        if not isinstance(payload, dict):
            return self._error(
                "INVALID_RESPONSE",
                "ServiceNow returned an invalid JSON response.",
                status_code=status_code,
            )

        return {"success": True, "status_code": status_code, **payload}

    def _configuration_error(self) -> dict[str, Any] | None:
        missing = []
        if not self.instance_url:
            missing.append("SERVICENOW_INSTANCE_URL")
        if not self.username:
            missing.append("SERVICENOW_USERNAME")
        if not self.password:
            missing.append("SERVICENOW_PASSWORD")
        if missing:
            return self._error(
                "CONFIGURATION_ERROR",
                f"Missing ServiceNow environment configuration: {', '.join(missing)}.",
            )
        if not self.instance_url.startswith(("http://", "https://")):
            return self._error(
                "CONFIGURATION_ERROR",
                "SERVICENOW_INSTANCE_URL must start with http:// or https://.",
            )
        return None

    def _resolve_incident_sys_id(
        self,
        incident_number_or_sys_id: str,
    ) -> str | None:
        identifier = str(incident_number_or_sys_id).strip()
        if len(identifier) == 32:
            return identifier
        return None

    @staticmethod
    def _get_result(payload: dict[str, Any]) -> Any:
        return payload.get("result")

    @staticmethod
    def _display_value(value: Any) -> Any:
        if isinstance(value, dict):
            return value.get("display_value") or value.get("value")
        return value

    @staticmethod
    def _priority_payload(priority: str | int) -> dict[str, str]:
        """Map a requested priority to ServiceNow impact and urgency values."""
        normalized = str(priority).strip().lower()
        names = {
            "1": ("1", "1"),
            "critical": ("1", "1"),
            "2": ("2", "1"),
            "high": ("2", "1"),
            "3": ("3", "2"),
            "moderate": ("3", "2"),
            "medium": ("3", "2"),
            "4": ("3", "3"),
            "low": ("3", "3"),
            "5": ("3", "3"),
            "planning": ("3", "3"),
        }
        impact, urgency = names.get(normalized, ("3", "3"))
        return {"impact": impact, "urgency": urgency}

    @staticmethod
    def _extract_servicenow_error(payload: Any) -> str | None:
        if not isinstance(payload, dict):
            return None
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            detail = error.get("detail")
            if message and detail:
                return f"{message}: {detail}"
            return str(message or detail or "")
        if isinstance(error, str):
            return error
        return None

    @staticmethod
    def _error(
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        details: str | None = None,
    ) -> dict[str, Any]:
        error: dict[str, Any] = {
            "success": False,
            "error_code": code,
            "error": message,
        }
        if status_code is not None:
            error["status_code"] = status_code
        if details:
            error["details"] = details
        return error
