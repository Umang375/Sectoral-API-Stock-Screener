"""Historical measures shared by the stock and tag views."""

from datetime import date

from app.models.stock import DailySnapshot
from app.services.market_calendar import get_anchor_trading_date


def stock_metrics(snaps: list[DailySnapshot], market_date: date | None, return_2y: float | None):
    """Use newest-first snapshots. Preserve the newest observation for tied anchors."""
    latest_snap = snaps[0]
    latest_price = latest_snap.close or latest_snap.ltp
    ref_date = latest_snap.snapshot_date
    valid_52w_prices = [
        s.high if s.high is not None else s.ltp for s in snaps
        if (s.high is not None or s.ltp is not None)
        and 0 <= (ref_date - s.snapshot_date).days <= 365
    ]
    max_price = max(valid_52w_prices) if valid_52w_prices else None

    drawdown_52w = (
        round(((latest_price - max_price) / max_price) * 100, 1)
        if (latest_price is not None and max_price and max_price > 0)
        else None
    )

    def get_anchor_ltp(target_days: int, min_days: int, max_days: int) -> float | None:
        candidates = [
            s for s in snaps
            if s.ltp is not None
            and min_days <= (ref_date - s.snapshot_date).days <= max_days
        ]
        if not candidates:
            return None
        target_d = get_anchor_trading_date(ref_date, target_days)
        anchor = min(candidates, key=lambda s: abs((s.snapshot_date - target_d).days))
        return anchor.close or anchor.ltp

    def calc_ret(past_val: float | None) -> float | None:
        if latest_price is not None and past_val is not None and past_val > 0:
            return round(((latest_price - past_val) / past_val) * 100, 2)
        return None

    return {
        "ltp": latest_price,
        "change_pct": latest_snap.change_pct if ref_date == market_date else None,
        "volume": latest_snap.volume,
        "drawdown_52w": drawdown_52w,
        "ret_1w": calc_ret(get_anchor_ltp(7, 4, 12)),
        "ret_1m": calc_ret(get_anchor_ltp(30, 20, 45)),
        "ret_3m": calc_ret(get_anchor_ltp(90, 65, 115)),
        "ret_6m": calc_ret(get_anchor_ltp(180, 140, 220)),
        "ret_1y": calc_ret(get_anchor_ltp(365, 300, 420)),
        "ret_2y": return_2y if return_2y is not None else calc_ret(get_anchor_ltp(730, 650, 800)),
    }
