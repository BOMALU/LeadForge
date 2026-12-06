"""audit safety constraints and lawful basis

Revision ID: c08f65a23784
Revises: 4cead797fd3b
Create Date: 2026-12-06 15:29:43.635131
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c08f65a23784"
down_revision: Union[str, None] = "4cead797fd3b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("campaigns") as batch_op:
        batch_op.add_column(
            sa.Column("lawful_basis", sa.String(length=255), nullable=False, server_default="B2B legitimate interest")
        )

    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.add_column(sa.Column("draft_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_emails_sent_draft_id", ["draft_id"], unique=False)
        batch_op.create_unique_constraint("uq_emails_sent_lead_draft", ["lead_id", "draft_id"])
        batch_op.create_foreign_key("fk_emails_sent_draft_id", "drafts", ["draft_id"], ["id"], ondelete="SET NULL")

    with op.batch_alter_table("outreach_queue") as batch_op:
        batch_op.create_unique_constraint("uq_outreach_queue_lead_draft", ["lead_id", "draft_id"])


def downgrade() -> None:
    with op.batch_alter_table("outreach_queue") as batch_op:
        batch_op.drop_constraint("uq_outreach_queue_lead_draft", type_="unique")

    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_constraint("fk_emails_sent_draft_id", type_="foreignkey")
        batch_op.drop_constraint("uq_emails_sent_lead_draft", type_="unique")
        batch_op.drop_index("ix_emails_sent_draft_id")
        batch_op.drop_column("draft_id")

    with op.batch_alter_table("campaigns") as batch_op:
        batch_op.drop_column("lawful_basis")
