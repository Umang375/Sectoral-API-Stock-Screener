"""Record tag inactivity and reversible review decisions."""

from alembic import op
import sqlalchemy as sa

revision = "20261221_02"
down_revision = "20261221_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("tag_states"):
        op.create_table(
            "tag_states",
            sa.Column("tag_id", sa.Integer, sa.ForeignKey("tags.id"), primary_key=True),
            sa.Column("empty_since", sa.Date),
            sa.Column("archived", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("merged_into_id", sa.Integer, sa.ForeignKey("tags.id")),
        )


def downgrade() -> None:
    op.drop_table("tag_states")
