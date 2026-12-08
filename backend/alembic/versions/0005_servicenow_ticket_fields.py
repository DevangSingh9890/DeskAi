"""Add optional ServiceNow references to tickets.

Revision ID: 0005_servicenow_ticket_fields
Revises: 0004_ticket_type_number
"""

from typing import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "0005_servicenow_ticket_fields"
down_revision: str | None = "0004_ticket_type_number"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("tickets")}

    if "servicenow_incident_number" not in columns:
        op.add_column(
            "tickets",
            sa.Column("servicenow_incident_number", sa.String(length=32), nullable=True),
        )
        op.create_index(
            "ix_tickets_servicenow_incident_number",
            "tickets",
            ["servicenow_incident_number"],
        )
    if "servicenow_sys_id" not in columns:
        op.add_column(
            "tickets",
            sa.Column("servicenow_sys_id", sa.String(length=32), nullable=True),
        )
        op.create_index(
            "ix_tickets_servicenow_sys_id",
            "tickets",
            ["servicenow_sys_id"],
        )
    if "servicenow_integration_status" not in columns:
        op.add_column(
            "tickets",
            sa.Column(
                "servicenow_integration_status",
                sa.String(length=20),
                nullable=True,
            ),
        )
    if "servicenow_error" not in columns:
        op.add_column(
            "tickets",
            sa.Column("servicenow_error", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("tickets")}

    if "servicenow_error" in columns:
        op.drop_column("tickets", "servicenow_error")
    if "servicenow_integration_status" in columns:
        op.drop_column("tickets", "servicenow_integration_status")
    if "servicenow_sys_id" in columns:
        op.drop_index(
            "ix_tickets_servicenow_sys_id",
            table_name="tickets",
        )
        op.drop_column("tickets", "servicenow_sys_id")
    if "servicenow_incident_number" in columns:
        op.drop_index(
            "ix_tickets_servicenow_incident_number",
            table_name="tickets",
        )
        op.drop_column("tickets", "servicenow_incident_number")
