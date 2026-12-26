"""Fixed, forward-only comparison. All price data comes from the daily NSE archive."""
import asyncio
import csv
from datetime import date, timedelta
import io
import logging
from statistics import fmean

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import select

from app.database import async_session_factory
from app.models.screener import BreakoutSession as Day, ScreenerRun
from app.models.stock import Stock
from app.services.market_calendar import is_trading_day, init_market_calendar
from app.services.price_repair import ARCHIVE, parse_closes
from app.services.tag_forecasting import closing_day, context_dates, market_now

START = date(2026, 12, 28)
MASTER = 1
LIMIT = 40
HORIZONS = (1, 5, 20)
GROUPS = ("master", "early", "strong")
log = logging.getLogger(__name__)


def schedule():
    """Index 20 is the preview. Indices 21..60 are signals, 61..81 are follow-up."""
    dates = context_dates(START, 22)
    while len(dates) < 21 + LIMIT + 1 + max(HORIZONS):
        day = dates[-1] + timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
        dates.append(day)
    return dates


def exchange_quotes(content, day):
    # Retain the whole equity file so new entrants have a point-in-time lookback.
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), skipinitialspace=True)
    symbols = {r["SYMBOL"].strip() for r in reader}
    ids = dict(enumerate(sorted(symbols)))
    rows = parse_closes(content, day, {s: i for i, s in ids.items()})
    if len(rows) < 500:
        raise ValueError("Incomplete exchange file")
    return {ids[r["stock_id"]]: [r["close"], r["volume"], r["change_pct"]] for r in rows}


def series(symbol, files):
    rows = [file.get(symbol) for file in files]
    if not all(rows):
        return None
    for last, current in zip(rows, rows[1:], strict=False):
        if current[2] <= -100 or abs(current[0] / (1 + current[2] / 100) / last[0] - 1) > .01:
            return None
    return rows


def classify(symbols, files):
    assert len(files) == 21
    signals = []
    for symbol in sorted(set(symbols)):
        obs = series(symbol, files)
        row = dict(symbol=symbol, master=bool(obs), early=False, strong=False)
        if obs:
            price, volume, _ = obs[-1]
            prior = [x[0] for x in obs[:-1]]
            multiple = volume / fmean(x[1] for x in obs[:-1])
            short, long = max(prior[-10:]), max(prior)
            row.update(close=price, high10=short, high20=long, multiple=round(multiple, 6),
                       early=price > short and multiple > 1.5,
                       strong=price > long and multiple > 2)
        signals.append(row)
    return signals


def settle(signals, files):
    """First price is next session's close. Last is the horizon close."""
    outcomes = {}
    groups = {}
    for row in signals:
        sym = row["symbol"]
        if row["master"] and (obs := series(sym, files)):
            outcomes[sym] = round(100 * (obs[-1][0] / obs[0][0] - 1), 6)
    for group in GROUPS:
        values = [outcomes[r["symbol"]] for r in signals if r[group] and r["symbol"] in outcomes]
        if values:
            groups[group] = dict(n=len(values), avg=fmean(values), win=100*fmean(v > 0 for v in values))
    return dict(returns=outcomes, groups=groups)


async def evaluate(db, dates, today):
    runs = dict((await db.exec(select(ScreenerRun.scan_date, ScreenerRun.stock_ids).where(
        ScreenerRun.screener_id == MASTER, ScreenerRun.scan_date.in_(dates[20:61])
    ))).all())
    symbols = dict((await db.exec(select(Stock.id, Stock.symbol))).all())
    stored = dict((await db.exec(select(Day.day, Day.results))).all())
    frozen = set((await db.exec(select(Day.day).where(Day.signals.is_not(None)))).all())
    for i in range(20, 21 + LIMIT):
        day = dates[i]
        if day > today or day not in stored or day not in runs:
            continue
        pending = [h for h in HORIZONS if i > 20 and dates[i+1+h] <= today
                   and str(h) not in stored[day]]
        if day in frozen and not pending:
            continue
        record = await db.get(Day, day)
        if day not in frozen:
            window = dates[i-20:i+1]
            if not all(d in stored for d in window):
                continue
            files = (await db.exec(select(Day.quotes).where(Day.day.in_(window)).order_by(Day.day))).all()
            record.signals = classify([symbols[k] for k in runs[day]], files)
            del files
        for h in pending:
            window = dates[i+1:i+2+h]
            if all(d in stored for d in window):
                files = (await db.exec(select(Day.quotes).where(Day.day.in_(window)).order_by(Day.day))).all()
                record.results = {**record.results, str(h): settle(record.signals, files)}
                del files
        await db.commit()


async def refresh():
    today = closing_day(market_now(), retry=True)
    dates = schedule()
    if today < dates[20]:
        return
    async with async_session_factory() as db:
        have = set((await db.exec(select(Day.day))).all())
        await db.rollback()
        missing = [d for d in dates if d <= today and d not in have]
        async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, timeout=15) as client:
            for day in missing:
                try:
                    response = await client.get(ARCHIVE.format(day))
                    response.raise_for_status()
                    quotes = await asyncio.to_thread(exchange_quotes, response.content, day)
                except (httpx.HTTPError, ValueError, KeyError, csv.Error):
                    log.exception("Unavailable NSE breakout archive for %s", day)
                    continue
                await db.execute(insert(Day).values(day=day, quotes=quotes, results={})
                                 .on_conflict_do_nothing(index_elements=["day"]))
                await db.commit()
        await evaluate(db, dates, today)


def summarize(rows):
    stats = {}
    for h in HORIZONS:
        groups = [results[str(h)]["groups"] for _, results in rows if str(h) in results]
        stats[str(h)] = {}
        for key in GROUPS:
            paired = [g for g in groups if key in g and "master" in g]
            if paired:
                stats[str(h)][key] = dict(days=len(paired), observations=sum(g[key]["n"] for g in paired),
                    avg=fmean(g[key]["avg"] for g in paired), win=fmean(g[key]["win"] for g in paired),
                    delta=fmean(g[key]["avg"] - g["master"]["avg"] for g in paired))
    return stats


async def report(db):
    dates = schedule()
    today = closing_day(market_now(), retry=True)
    days = [d for d in dates[21:21+LIMIT] if d <= today]
    rows = (await db.exec(select(Day.day, Day.results).where(
        Day.day.in_(days), Day.signals.is_not(None)).order_by(Day.day))).all()
    latest = rows[-1][0] if rows else dates[20]
    signals = (await db.exec(select(Day.signals).where(Day.day == latest))).first()
    return dict(start=START, end=dates[20+LIMIT], final=dates[-1], limit=LIMIT,
                elapsed=len(days), recorded=len(rows), latest=latest if signals is not None else None,
                preview=not rows, signals=signals or [], stats=summarize(rows))


if __name__ == "__main__":
    async def main():
        await init_market_calendar()
        await refresh()
    asyncio.run(main())
