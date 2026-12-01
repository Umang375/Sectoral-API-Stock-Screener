"""Join the main schema migrations with screener intelligence.

Revision ID: 20261122_02
Revises: 0004_add_market_holidays, 20261120_01
Create Date: 2026-11-22
"""

from collections.abc import Sequence


revision: str = "20261122_02"
down_revision: tuple[str, str] = ("0004_add_market_holidays", "20261120_01")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Join migration branches; schema changes live in the parent revisions."""


def downgrade() -> None:
    """Split migration branches; parent schemas remain unchanged."""
