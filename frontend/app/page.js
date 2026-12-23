import { getAllStocks, getAllTags, getCandidates, getDashboard, getTagForecasts } from '@/lib/api';
import StockHeatmapTable from '@/components/SectorHeatmap/StockHeatmapTable';
import { Forecasts, StockLink } from '@/components/Market';
import Activity from '@/components/Dashboard/StockLifecycleBoxes';
import Leaders from '@/components/Dashboard/Leaders';

export const dynamic = 'force-dynamic';

export default async function DashboardPage() {
  const results = await Promise.allSettled([
    getDashboard(), getAllTags(), getAllStocks(), getCandidates(5, 10), getTagForecasts(),
  ]);
  const [data, tags, stocks, candidates, forecasts] = results.map(result => result.value);
  const active = tags?.filter(t => t.status === 'Active');
  const advances = stocks?.filter(s => s.return_1d > 0).length;
  const declines = stocks?.filter(s => s.return_1d < 0).length;
  const stats = [
    ['Stocks', stocks?.length], ['Active tags', active?.length],
    ['Fresh quotes', stocks?.filter(s => Number.isFinite(s.return_1d)).length],
    ['Advances', advances, 'text-green'], ['Declines', declines, 'text-red'],
    ['Alerts today', data?.alerts_today],
  ];

  return (
    <>
      <div className="page-head">
        <h1>Market overview</h1>
        <span>{data?.last_updated ? `As of ${data.last_updated}` : 'End of day'}</span>
      </div>
      <dl className="summary">
        {stats.map(([title, value, color]) => (
          <div key={title}><dt>{title}</dt><dd className={color}>{value ?? '—'}</dd></div>
        ))}
      </dl>
      <div className="overview">
        <Leaders tags={active} />
        <Forecasts data={forecasts} tags={active} />
        <section className="panel">
          <div className="section-head"><h2>Screener hits</h2><small>5-session history</small></div>
          {candidates?.length ? <div className="scroll"><table className="ledger">
            <thead><tr><th>Stock</th><th>Screener</th><th>Signals</th><th title="Smoothed historical probability of a positive return">Positive rate</th></tr></thead>
            <tbody>{candidates.map(c => (
              <tr key={c.screener_id + '-' + c.symbol + c.signal_date}>
                <td><StockLink symbol={c.symbol} /></td><td>{c.screener_name}</td>
                <td>{c.historical_sample_size}</td>
                <td>{c.historical_sample_size ? c.historical_probability_pct.toFixed(1) + '%' : '—'}</td>
              </tr>
            ))}</tbody>
          </table></div> : <p className="empty-state">{candidates ? 'No scored hits yet' : 'Screener results unavailable'}</p>}
        </section>
        <Activity dashboard={data} />
      </div>
      {stocks ? <StockHeatmapTable stocks={stocks} title="Stock performance" subtitle="" defaultLimit={10} /> : <p className="empty-state">Stock prices unavailable</p>}
    </>
  );
}
