"""Persist weekly tag forecasts independently of historical stock scores."""

from alembic import op
import sqlalchemy as sa

revision = "20261221_01"
down_revision = "20261122_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("tag_forecasts"):
        return  # Fresh installs can also use SQLModel.create_all.
    op.create_table(
        "tag_forecasts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tag_id", sa.Integer, sa.ForeignKey("tags.id"), nullable=False),
        sa.Column("as_of_date", sa.Date, nullable=False),
        sa.Column("week_start", sa.Date, nullable=False),
        sa.Column("week_end", sa.Date, nullable=False),
        sa.Column("sessions", sa.Integer, nullable=False),
        sa.Column("observations", sa.Integer, nullable=False),
        sa.Column("model_version", sa.String(200), nullable=False),
        sa.Column("predicted_return_pct", sa.Float, nullable=False),
        sa.UniqueConstraint("tag_id", "week_start", "model_version", name="uq_tag_forecast_week"),
    )
    for key in ("tag_id", "week_start"):
        op.create_index(f"ix_tag_forecasts_{key}", "tag_forecasts", [key])


def downgrade() -> None:
    op.drop_table("tag_forecasts")
