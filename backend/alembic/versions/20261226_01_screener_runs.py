"""Preserve the actual set of matches from each successful screener run."""

from alembic import op
import sqlalchemy as sa

revision = "20261226_01"
down_revision = "20261221_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("screener_runs"):
        op.create_table(
            "screener_runs",
            sa.Column("screener_id", sa.Integer, sa.ForeignKey("screeners.id"), primary_key=True),
            sa.Column("scan_date", sa.Date, primary_key=True),
            sa.Column("stock_ids", sa.JSON, nullable=False),
        )
    # The legacy schema has no evidence of successful zero-match runs.
    # Never infer those from a date with only historical price imports.
    op.execute("""
        INSERT INTO screener_runs (screener_id, scan_date, stock_ids)
        SELECT screener_id, snapshot_date, json_agg(DISTINCT stock_id ORDER BY stock_id)
        FROM daily_snapshots
        WHERE raw_data->>'source' IS DISTINCT FROM 'yahoo_finance_backfill'
        GROUP BY screener_id, snapshot_date
        ON CONFLICT (screener_id, scan_date) DO NOTHING
    """)


def downgrade() -> None:
    op.drop_table("screener_runs")
