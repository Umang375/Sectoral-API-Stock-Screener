import Link from 'next/link';

export function Change({ value }) {
  if (!Number.isFinite(value)) return <span className="muted">—</span>;
  return <span className={value > 0 ? 'text-green' : value < 0 ? 'text-red' : ''}>
    {value > 0 ? '+' : ''}{value.toFixed(2)}%
  </span>;
}

export function TagLink({ label }) {
  return <Link className="tag-name" href={`/tags/${encodeURIComponent(label)}`}>{label}</Link>;
}

export function StockLink({ symbol }) {
  return <Link href={`/stocks/${encodeURIComponent(symbol)}`}>{symbol}</Link>;
}

export function shortDate(date) {
  return date ? new Date(date).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' }) : '—';
}

export function Forecasts({ data, history = false, tags }) {
  const rows = data?.items ?? [];
  const first = rows[0];
  return (
    <section className="panel forecasts">
      <div className="section-head">
        <h2>Weekly forecasts</h2>
        <small>TimesFM · Experimental</small>
      </div>
      {!history && <Link href="/tags/manage#eligibility" className="eligibility-link">Check tag eligibility →</Link>}
      {!history && first && <p className="week">{shortDate(first.week_start)} – {shortDate(first.week_end)} · {first.sessions} sessions</p>}
      {!first ? (
        <>
        <div className="waiting">
          <strong>{!data ? 'Forecasts unavailable' : data.enabled ? 'No qualifying forecast yet' : 'Forecasts are off'}</strong>
          {data && <p>Weekly estimates require {data.min_sessions} consecutive sessions with at least {data.min_contributors} stocks per day.</p>}
        </div>
        {tags?.length > 0 && data && (
          <div className="coverage">
            <h3>Active tags by size</h3>
            {[[3, 4], [5, 9], [10, Infinity]].map(([min, max]) => {
              const count = tags.filter(t => t.stock_count >= min && t.stock_count <= max).length;
              return <div key={min}>
                <span>{min}{max === Infinity ? '+' : '–' + max} stocks</span>
                <div><i style={{ width: (count / tags.length * 100) + '%' }} /></div>
                <b>{count}</b>
              </div>;
            })}
          </div>
        )}
        </>
      ) : (
        <div className="scroll">
          <table className="ledger">
            <thead><tr><th>{history ? 'Week' : 'Tag'}</th><th>History</th><th>Forecast</th><th>Actual</th></tr></thead>
            <tbody>{rows.map(row => (
              <tr key={row.label + row.week_start} title={`As of ${row.as_of_date} · ${row.observations} observations`}>
                <td>{history ? `${shortDate(row.week_start)} – ${shortDate(row.week_end)}` : <TagLink label={row.label} />}</td>
                <td>{row.observations}d{row.short_history && <small className="short-history">Short history</small>}</td>
                <td><Change value={row.predicted_return_pct} /></td>
                <td><Change value={row.realised_return_pct} /></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}
