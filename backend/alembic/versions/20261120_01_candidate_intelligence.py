"""Add auditable screener intelligence tables.

Revision ID: 20261120_01
Revises:
Create Date: 2026-11-20
"""

from collections.abc import Sequence

from alembic import context, op
import sqlalchemy as sa


revision: str = "20261120_01"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The project predates Alembic revisions and bootstraps its base schema with
    # SQLModel.create_all(). This first revision must tolerate those tables
    # already existing while still producing useful offline SQL.
    existing_tables = (
        set()
        if context.is_offline_mode()
        else set(sa.inspect(op.get_bind()).get_table_names())
    )

    if "market_prices" not in existing_tables:
        op.create_table(
            "market_prices",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("stock_id", sa.Integer(), nullable=False),
            sa.Column("price_date", sa.Date(), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.Column("volume", sa.Integer(), nullable=True),
            sa.Column("change_pct", sa.Float(), nullable=True),
            sa.Column("source", sa.String(length=50), nullable=False),
            sa.Column("captured_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["stock_id"], ["stocks.id"]),
            sa.UniqueConstraint("stock_id", "price_date", name="uq_market_price_stock_date"),
        )
        op.create_index("ix_market_prices_stock_id", "market_prices", ["stock_id"])
        op.create_index("ix_market_prices_price_date", "market_prices", ["price_date"])

    # Copy legacy prices but do not create signals here: campaign-aware signal
    # backfill needs application logic to exclude Yahoo rows and collapse repeats.
    if context.is_offline_mode() or "daily_snapshots" in existing_tables:
        op.execute(
            """
            INSERT INTO market_prices
                (stock_id, price_date, close, volume, change_pct, source, captured_at)
            SELECT DISTINCT ON (stock_id, snapshot_date)
                stock_id,
                snapshot_date,
                ltp,
                volume,
                change_pct,
                CASE
                    WHEN raw_data ->> 'source' = 'yahoo_finance_backfill'
                        THEN 'yahoo_finance_legacy'
                    ELSE 'chartlink_snapshot'
                END,
                created_at
            FROM daily_snapshots
            ORDER BY stock_id, snapshot_date, created_at DESC
            ON CONFLICT (stock_id, price_date) DO NOTHING
            """
        )

    if "screener_signals" not in existing_tables:
        op.create_table(
            "screener_signals",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("stock_id", sa.Integer(), nullable=False),
            sa.Column("screener_id", sa.Integer(), nullable=False),
            sa.Column("source_snapshot_id", sa.Integer(), nullable=True),
            sa.Column("signal_date", sa.Date(), nullable=False),
            sa.Column("last_seen_date", sa.Date(), nullable=False),
            sa.Column("reference_price", sa.Float(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["stock_id"], ["stocks.id"]),
            sa.ForeignKeyConstraint(["screener_id"], ["screeners.id"]),
            sa.ForeignKeyConstraint(
                ["source_snapshot_id"], ["daily_snapshots.id"], ondelete="SET NULL"
            ),
            sa.UniqueConstraint(
                "stock_id", "screener_id", "signal_date", name="uq_screener_signal_entry"
            ),
        )
        op.create_index("ix_screener_signals_stock_id", "screener_signals", ["stock_id"])
        op.create_index("ix_screener_signals_screener_id", "screener_signals", ["screener_id"])
        op.create_index(
            "ix_screener_signals_source_snapshot_id",
            "screener_signals",
            ["source_snapshot_id"],
        )
        op.create_index("ix_screener_signals_signal_date", "screener_signals", ["signal_date"])
        op.create_index(
            "ix_screener_signals_last_seen_date", "screener_signals", ["last_seen_date"]
        )

    if "signal_outcomes" not in existing_tables:
        op.create_table(
            "signal_outcomes",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("signal_id", sa.Integer(), nullable=False),
            sa.Column("horizon_trading_days", sa.Integer(), nullable=False),
            sa.Column("target_date", sa.Date(), nullable=False),
            sa.Column("exit_price", sa.Float(), nullable=False),
            sa.Column("return_pct", sa.Float(), nullable=False),
            sa.Column("is_positive", sa.Boolean(), nullable=False),
            sa.Column("benchmark_return_pct", sa.Float(), nullable=True),
            sa.Column("calculated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["signal_id"], ["screener_signals.id"]),
            sa.UniqueConstraint(
                "signal_id", "horizon_trading_days", name="uq_signal_outcome_horizon"
            ),
        )
        op.create_index("ix_signal_outcomes_signal_id", "signal_outcomes", ["signal_id"])
        op.create_index(
            "ix_signal_outcomes_horizon_trading_days",
            "signal_outcomes",
            ["horizon_trading_days"],
        )
        op.create_index("ix_signal_outcomes_target_date", "signal_outcomes", ["target_date"])

    if "stock_forecasts" not in existing_tables:
        op.create_table(
            "stock_forecasts",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("stock_id", sa.Integer(), nullable=False),
            sa.Column("as_of_date", sa.Date(), nullable=False),
            sa.Column("horizon_trading_days", sa.Integer(), nullable=False),
            sa.Column("model_name", sa.String(length=100), nullable=False),
            sa.Column("model_version", sa.String(length=200), nullable=False),
            sa.Column("predicted_return_pct", sa.Float(), nullable=False),
            sa.Column("q10_return_pct", sa.Float(), nullable=True),
            sa.Column("q50_return_pct", sa.Float(), nullable=True),
            sa.Column("q90_return_pct", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["stock_id"], ["stocks.id"]),
            sa.UniqueConstraint(
                "stock_id",
                "as_of_date",
                "horizon_trading_days",
                "model_name",
                "model_version",
                name="uq_stock_forecast_version",
            ),
        )
        op.create_index("ix_stock_forecasts_stock_id", "stock_forecasts", ["stock_id"])
        op.create_index("ix_stock_forecasts_as_of_date", "stock_forecasts", ["as_of_date"])
        op.create_index(
            "ix_stock_forecasts_horizon_trading_days",
            "stock_forecasts",
            ["horizon_trading_days"],
        )

    if "candidate_scores" not in existing_tables:
        op.create_table(
            "candidate_scores",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("signal_id", sa.Integer(), nullable=False),
            sa.Column("forecast_id", sa.Integer(), nullable=True),
            sa.Column("as_of_date", sa.Date(), nullable=False),
            sa.Column("horizon_trading_days", sa.Integer(), nullable=False),
            sa.Column("historical_probability", sa.Float(), nullable=False),
            sa.Column("historical_sample_size", sa.Integer(), nullable=False),
            sa.Column("forecast_probability", sa.Float(), nullable=True),
            sa.Column("final_probability", sa.Float(), nullable=False),
            sa.Column("status", sa.String(length=50), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["signal_id"], ["screener_signals.id"]),
            sa.ForeignKeyConstraint(["forecast_id"], ["stock_forecasts.id"]),
            sa.UniqueConstraint(
                "signal_id", "as_of_date", "horizon_trading_days", name="uq_candidate_score_date"
            ),
        )
        op.create_index("ix_candidate_scores_signal_id", "candidate_scores", ["signal_id"])
        op.create_index("ix_candidate_scores_forecast_id", "candidate_scores", ["forecast_id"])
        op.create_index("ix_candidate_scores_as_of_date", "candidate_scores", ["as_of_date"])
        op.create_index(
            "ix_candidate_scores_horizon_trading_days",
            "candidate_scores",
            ["horizon_trading_days"],
        )


def downgrade() -> None:
    op.drop_table("candidate_scores")
    op.drop_table("stock_forecasts")
    op.drop_table("signal_outcomes")
    op.drop_table("screener_signals")
    op.drop_table("market_prices")
