"""Add isolated daily observations for the breakout comparison."""
from alembic import op
import sqlalchemy as sa

revision = "20261226_02"
down_revision = "20261226_01"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("breakout_sessions"):
        op.create_table(
            "breakout_sessions",
            sa.Column("day", sa.Date, primary_key=True),
            sa.Column("quotes", sa.JSON, nullable=False),
            sa.Column("signals", sa.JSON),
            sa.Column("results", sa.JSON, nullable=False),
        )


def downgrade():
    op.drop_table("breakout_sessions")
