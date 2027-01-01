"""add ta_questions table

Revision ID: d2f8c6a41b97
Revises: b4e7a1c93f20
Create Date: 2027-01-01 20:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'd2f8c6a41b97'
down_revision: Union[str, Sequence[str], None] = 'b4e7a1c93f20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "ta_questions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("course_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("student_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("answered", sa.Boolean(), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=True),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_ta_questions_course_id"), "ta_questions", ["course_id"], unique=False)
    op.create_index(op.f("ix_ta_questions_student_id"), "ta_questions", ["student_id"], unique=False)
    op.create_index(op.f("ix_ta_questions_created_at"), "ta_questions", ["created_at"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_ta_questions_created_at"), table_name="ta_questions")
    op.drop_index(op.f("ix_ta_questions_student_id"), table_name="ta_questions")
    op.drop_index(op.f("ix_ta_questions_course_id"), table_name="ta_questions")
    op.drop_table("ta_questions")
