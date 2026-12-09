"""Add paper PDF location and processing state."""

import sqlalchemy as sa
from alembic import op

revision = "727f6de2a98c"
down_revision = "8e5317bbf8b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("pdf_path", sa.String(), nullable=True))
    op.add_column(
        "papers", sa.Column("processing_stage", sa.String(), server_default="pending", nullable=False)
    )
    op.add_column("papers", sa.Column("processing_error", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_papers_processing_stage",
        "papers",
        "processing_stage IN ('pending', 'downloaded', 'parsed', 'failed')",
    )
    op.execute("UPDATE papers SET processing_stage = 'parsed' WHERE pdf_processed")


def downgrade() -> None:
    op.drop_constraint("ck_papers_processing_stage", "papers", type_="check")
    op.drop_column("papers", "processing_error")
    op.drop_column("papers", "processing_stage")
    op.drop_column("papers", "pdf_path")
