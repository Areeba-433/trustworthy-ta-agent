"""add course_resources table

Revision ID: 3d5b42826f48
Revises: 21e0bfbacf2f
Create Date: 2026-12-05 18:11:32.970783

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '3d5b42826f48'
down_revision: Union[str, Sequence[str], None] = '21e0bfbacf2f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "course_resources",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("course_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("uploaded_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column(
            "file_type",
            sa.Enum("PDF", "DOCX", "PPTX", "CODE", "TEXT", "AUDIO", name="resource_file_type"),
            nullable=False,
        ),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column(
            "status",
            sa.Enum("UPLOADED", "PROCESSING", "READY", "FAILED", name="resource_status"),
            nullable=False,
            server_default=sa.text("'UPLOADED'"),
        ),
        sa.Column("status_message", sa.Text(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("course_id", "sha256", name="uq_course_resources_course_sha256"),
    )
    op.create_index(
        op.f("ix_course_resources_course_id"),
        "course_resources",
        ["course_id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_course_resources_course_id"), table_name="course_resources")
    op.drop_table("course_resources")
    # Postgres keeps enum types after their table is dropped, so drop them explicitly.
    sa.Enum(name="resource_status").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="resource_file_type").drop(op.get_bind(), checkfirst=True)