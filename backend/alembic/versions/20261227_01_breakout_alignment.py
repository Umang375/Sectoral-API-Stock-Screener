"""Isolate point-in-time tag evidence from the existing experiment."""
from alembic import op
import sqlalchemy as sa

revision = "20261227_01"
down_revision = "20261226_02"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("breakout_alignment"):
        op.create_table(
            "breakout_alignment",
            sa.Column("day", sa.Date, primary_key=True),
            sa.Column("symbol", sa.String(50), primary_key=True),
            sa.Column("captured_utc", sa.String(40), nullable=False),
            sa.Column("early", sa.Boolean, nullable=False),
            sa.Column("strong", sa.Boolean, nullable=False),
            sa.Column("direction", sa.String(12), nullable=False),
            sa.Column("model", sa.String(200), nullable=False),
            sa.Column("tags", sa.JSON, nullable=False),
        )
    op.execute("""
        CREATE VIEW breakout_alignment_review AS
        SELECT a.*,
            (b.results->'1'->'returns'->>a.symbol)::double precision AS return_1,
            (b.results->'5'->'returns'->>a.symbol)::double precision AS return_5,
            (b.results->'20'->'returns'->>a.symbol)::double precision AS return_20
        FROM breakout_alignment a JOIN breakout_sessions b ON b.day = a.day
    """)


def downgrade():
    op.execute("DROP VIEW breakout_alignment_review")
    op.drop_table("breakout_alignment")
