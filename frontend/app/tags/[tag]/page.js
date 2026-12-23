import Link from 'next/link';
import { getTagDailyReturns, getTagForecasts, getTagReturns, getTagStocks } from '@/lib/api';
import { Change, Forecasts, shortDate, StockLink } from '@/components/Market';

function DailyChart({ days }) {
  const series = [...days].reverse();
  const peak = Math.max(...series.map(d => Math.abs(d.avg_return_pct)), 0.01);
  return (
    <section className="panel">
      <div className="section-head"><h2>Daily returns</h2><small>{days.length} sessions</small></div>
      {!days.length ? <p className="empty-state">No daily observations</p> : <>
        <div className="daily-chart" role="img" aria-label="Daily equal-weight tag returns">
          {series.map(d => {
            const y = d.avg_return_pct / peak * 48;
            return <div key={d.snapshot_date} title={`${d.snapshot_date} · ${d.avg_return_pct.toFixed(2)}%`}>
              <i style={{ height: Math.abs(y) + '%', top: Math.min(50, 50 - y) + '%',
                background: y >= 0 ? 'var(--green)' : 'var(--red)' }} />
            </div>;
          })}
        </div>
        <div className="axis"><span>{shortDate(series[0].snapshot_date)}</span><span>{shortDate(days[0].snapshot_date)}</span></div>
        <div className="scroll"><table className="ledger">
          <thead><tr><th>Session</th><th>Average</th><th>Median</th><th>Up / Down</th><th>Stocks</th></tr></thead>
          <tbody>{days.map(d => <tr key={d.snapshot_date}><td>{shortDate(d.snapshot_date)}</td>
            <td><Change value={d.avg_return_pct} /></td><td><Change value={d.median_return_pct} /></td>
            <td>{d.advancing_count} / {d.declining_count}</td><td>{d.stock_count}</td></tr>)}</tbody>
        </table></div>
      </>}
    </section>
  );
}

export default async function TagDetailPage({ params }) {
  const label = decodeURIComponent((await params).tag);
  const results = await Promise.allSettled([
    getTagDailyReturns(label, 60), getTagReturns(label, 12), getTagStocks(label), getTagForecasts(label),
  ]);
  const [daily, weekly, stocks, forecasts] = results.map(result => result.value);
  return (
    <>
      <Link href="/tags">← Tags & sectors</Link>
      <div className="page-head"><h1 className="tag-name">{label}</h1>
        {stocks && <span>{stocks.length} active stocks</span>}
      </div>
      <div className={forecasts?.items.length ? "overview" : "overview no-forecasts"}>
        {daily ? <DailyChart days={daily.returns} /> : <p role="alert">Daily data unavailable</p>}
        <Forecasts data={forecasts} history />
        <section className="panel">
          <div className="section-head"><h2>Constituents</h2></div>
          {stocks?.length ? <div className="scroll"><table className="ledger">
            <thead><tr><th>Stock</th><th>Price (₹)</th><th>1D</th></tr></thead>
            <tbody>{stocks.map(s => <tr key={s.symbol}>
              <td><StockLink symbol={s.symbol} /> <small>{s.name}</small></td>
              <td>{s.ltp?.toLocaleString('en-IN') ?? '—'}</td><td><Change value={s.change_pct} /></td>
            </tr>)}</tbody>
          </table></div> : <p className="empty-state">{stocks ? 'No active stocks' : 'Stocks unavailable'}</p>}
        </section>
        <section className="panel">
          <div className="section-head"><h2>Weekly returns</h2></div>
          {weekly?.returns.length ? <div className="scroll"><table className="ledger">
            <thead><tr><th>Week</th><th>Average</th><th>Median</th><th>Stocks</th></tr></thead>
            <tbody>{weekly.returns.map(w => <tr key={w.week_start}>
              <td>{shortDate(w.week_start)} – {shortDate(w.week_end)}</td>
              <td><Change value={w.is_complete ? w.avg_return_pct : null} /></td>
              <td><Change value={w.is_complete ? w.median_return_pct : null} /></td><td>{w.stock_count}</td>
            </tr>)}</tbody>
          </table></div> : <p className="empty-state">{weekly ? 'No weekly observations' : 'Weekly data unavailable'}</p>}
        </section>
      </div>
    </>
  );
}
