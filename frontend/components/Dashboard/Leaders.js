'use client';

import { useState } from 'react';
import { Change, TagLink } from '@/components/Market';
import AdvanceDeclineBar from '@/components/SectorHeatmap/AdvanceDeclineBar';

export default function Leaders({ tags }) {
  const [period, setPeriod] = useState('1D');
  const key = 'return_' + period.toLowerCase();
  const sorted = tags?.filter(t => Number.isFinite(t[key])).sort((a, b) => b[key] - a[key]) ?? [];
  const rows = sorted.length > 6 ? [...sorted.slice(0, 3), ...sorted.slice(-3)] : sorted;
  return (
    <section className="panel">
      <div className="section-head">
        <h2>Tag movers</h2>
        <div className="switch">
          {['1D', '1W', '1M'].map(p => <button key={p} aria-pressed={period === p} onClick={() => setPeriod(p)}>{p}</button>)}
        </div>
      </div>
      {rows.length ? <div className="scroll"><table className="ledger movers">
        <thead><tr><th>Tag</th><th>Stocks</th><th>Daily breadth</th><th>{period} return</th></tr></thead>
        <tbody>{rows.map((tag, i) => (
          <tr key={tag.id} className={i === 3 && sorted.length > 6 ? 'split' : ''}>
            <td><TagLink label={tag.label} /></td>
            <td>{tag.stock_count}</td>
            <td><AdvanceDeclineBar advancing={tag.advancing_count} declining={tag.declining_count} unchanged={tag.unchanged_count} /></td>
            <td><Change value={tag[key]} /></td>
          </tr>
        ))}</tbody>
      </table></div> : <p className="empty-state">{tags ? 'No active tags with returns' : 'Tag returns unavailable'}</p>}
    </section>
  );
}
