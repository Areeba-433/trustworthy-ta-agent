"""link deadlines to announcements

Revision ID: f1c4d8e27a63
Revises: e7a3b9c51d20
Create Date: 2027-01-01 21:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'f1c4d8e27a63'
down_revision: Union[str, Sequence[str], None] = 'e7a3b9c51d20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "course_deadlines",
        sa.Column("announcement_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_course_deadlines_announcement_id",
        "course_deadlines",
        "announcements",
        ["announcement_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_unique_constraint(
        "uq_course_deadlines_announcement_id", "course_deadlines", ["announcement_id"]
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("uq_course_deadlines_announcement_id", "course_deadlines", type_="unique")
    op.drop_constraint("fk_course_deadlines_announcement_id", "course_deadlines", type_="foreignkey")
    op.drop_column("course_deadlines", "announcement_id")
