'use client';

import { useState } from 'react';
import { Change, shortDate, StockLink } from '@/components/Market';

const filters = {
  master: ['Master', 'Master matches with a complete 20-session history'],
  early: ['Early Breakout', 'Close above the previous 10 closes · Volume above 1.5× the 20-session average'],
  strong: ['Strong Breakout', 'Close above the previous 20 closes · Volume above 2× the 20-session average'],
};

export default function BreakoutTracker({ data }) {
  const [group, setGroup] = useState('early');
  const [horizon, setHorizon] = useState(5);
  if (!data) return <p className="empty-state">Breakout tracking unavailable</p>;
  const { signals, stats, recorded, limit, elapsed, start, end, final } = data;
  const rows = signals.filter(row => row[group]).sort((a, b) => b.multiple - a.multiple);
  const skipped = signals.filter(row => !row.master).length;
  return (
    <div className="breakout-tracker">
      <div className="scan-controls">
        <b>Forward test · {elapsed} / {limit} sessions</b>
        <span>{shortDate(start)} – {shortDate(end)} · {recorded} scans recorded · Final outcomes by {shortDate(final)}</span>
      </div>
      <progress value={elapsed} max={limit} aria-label="Forward test sessions elapsed" />
      <div className="scan-controls">
        <strong>Average return by holding period</strong>
        <div className="switch" role="group" aria-label="Holding period">
          {[1, 5, 20].map(h => <button key={h} aria-pressed={horizon === h} onClick={() => setHorizon(h)}>
            {h} {h === 1 ? 'session' : 'sessions'}
          </button>)}
        </div>
      </div>
      <div className="scroll">
        <table className="ledger">
          <thead><tr><th>Screen</th><th>Scan days</th><th>Observations</th><th>Mean return</th><th>vs master</th><th>Win rate</th></tr></thead>
          <tbody>{Object.entries(filters).map(([key, [name]]) => {
            const result = stats[horizon][key];
            return <tr key={key}>
              <td>{name}</td><td>{result?.days ?? 0}</td><td>{result?.observations ?? 0}</td>
              <td><Change value={result?.avg} /></td>
              <td>{key === 'master' || !result ? '—' : (result.delta > 0 ? '+' : '') + result.delta.toFixed(2) + ' pp'}</td>
              <td>{result ? result.win.toFixed(1) + '%' : '—'}</td>
            </tr>;
          })}</tbody>
        </table>
      </div>
      <p className="scan-caption">Entry at next close · Equal weight per scan day · Compared on matching dates before costs</p>
      <div className="scan-controls">
        <div className="scan-filters" role="group" aria-label="Breakout filter">
          {Object.entries(filters).map(([key, [name]]) => (
            <button key={key} aria-pressed={group === key} onClick={() => setGroup(key)}>
              {name} <b>{signals.filter(row => row[key]).length}</b>
            </button>
          ))}
        </div>
        <span>{data.preview ? 'Preview only' : 'Latest scan'} · {shortDate(data.latest)}</span>
      </div>
      <div className="scan-caption">
        <span>{filters[group][1]}</span>
        {skipped > 0 && <span>{skipped} excluded for incomplete history</span>}
      </div>
      {rows.length ? <div className="scroll" key={group}>
        <table className="ledger">
          <thead><tr><th>Stock</th><th>Volume / avg</th><th>Close</th><th>Prior 10 high</th><th>Prior 20 high</th><th>Early</th><th>Strong</th></tr></thead>
          <tbody>{rows.map(r => <tr key={r.symbol}>
            <td><StockLink symbol={r.symbol} /></td><td>{r.multiple.toFixed(2)}×</td>
            <td>{r.close.toFixed(2)}</td><td>{r.high10.toFixed(2)}</td><td>{r.high20.toFixed(2)}</td>
            <td>{r.early ? 'Yes' : '—'}</td><td>{r.strong ? 'Yes' : '—'}</td>
          </tr>)}</tbody>
        </table>
      </div> : <p className="empty-state">{data.latest ? 'No matches in this scan' : 'Waiting for a completed scan'}</p>}
    </div>
  );
}
