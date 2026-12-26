'use client';

import { useState } from 'react';
import { shortDate, StockLink } from '@/components/Market';
import BreakoutTracker from './BreakoutTracker';

const rules = {
  'Fresh Entry': 'First recorded match in the latest scan',
  'Re-entry': 'Back after at least five missed scans',
  'Dropped Today': 'Matched the previous scan and missed the latest',
  Recurring: 'Matched again within five scans',
  Persistent: 'Matched all five latest scans',
  'Off Radar': 'Absent for 2–14 scans',
  Dormant: 'Absent for 15 or more scans',
};
const statuses = Object.keys(rules);
const windows = [5, 10, 20];
const count = (row, size) => row.hits.slice(-size).split('1').length - 1;

function ScanHistory({ row, dates }) {
  const history = dates.slice(-5);
  const summary = history.map((day, i) =>
    shortDate(day) + (row.hits.slice(-5)[i] === '1' ? ' matched' : ' missed')).join(', ');
  return (
    <span className="scan-trail" role="img" title={summary} aria-label={summary}>
      {history.map((day, i) => <i key={day} data-hit={row.hits.slice(-5)[i]} />)}
    </span>
  );
}

function Matches({ activity }) {
  const [status, setStatus] = useState('');
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState({ size: 0, ascending: false });
  const [page, setPage] = useState(0);
  const { items = [], dates = [] } = activity || {};
  if (!dates.length) return <p className="empty-state">{activity ? 'No completed scans yet' : 'Scan history unavailable'}</p>;

  const filtered = items.filter(row => row.symbol.includes(query.trim().toUpperCase()));
  const visible = filtered.filter(row => !status || row.status === status);
  const size = 25;
  const current = Math.min(page, Math.max(0, Math.ceil(visible.length / size) - 1));
  const start = current * size;
  visible.sort((a, b) => {
    if (sort.size) {
      const diff = count(a, sort.size) - count(b, sort.size);
      if (diff) return sort.ascending ? diff : -diff;
    }
    return statuses.indexOf(a.status) - statuses.indexOf(b.status) ||
      (b.previous || '').localeCompare(a.previous || '') || a.symbol.localeCompare(b.symbol);
  });

  return (
    <>
      <div className="scan-controls">
        <div className="scan-filters" role="group" aria-label="Filter stock activity">
          {['', ...statuses].map(key => (
            <button key={key} title={rules[key]} aria-pressed={status === key}
              onClick={() => { setStatus(key); setPage(0); }}>
              {key || 'All'} <b>{key ? filtered.filter(row => row.status === key).length : filtered.length}</b>
            </button>
          ))}
        </div>
        <input type="search" placeholder="Find symbol" aria-label="Find scanned symbol" value={query}
          onChange={e => { setQuery(e.target.value); setPage(0); }} />
      </div>
      <div className="scan-caption">
        <span>{rules[status] || 'Matches across completed scans'} · Latest on the right</span>
        <span>{dates.length} scans · {shortDate(dates[0])} – {shortDate(dates.at(-1))}</span>
      </div>
      {!visible.length ? <p className="empty-state">No matches for this filter</p> : (
        <div className="scroll">
          <table className="ledger">
            <thead><tr>
              <th>Stock</th><th>Status</th><th>Last 5</th>
              {windows.map(n => <th key={n} aria-sort={sort.size === n ? sort.ascending ? 'ascending' : 'descending' : 'none'}>
                <button title="Sort by match count" onClick={() => {
                  setSort({ size: n, ascending: sort.size === n && !sort.ascending });
                  setPage(0);
                }}>{n} scans {sort.size === n ? sort.ascending ? '↑' : '↓' : '↕'}</button>
              </th>)}
              <th title="Most recent match before the latest scan">Previous hit</th>
            </tr></thead>
            <tbody>{visible.slice(start, start + size).map(row => (
              <tr key={row.symbol}>
                <td><StockLink symbol={row.symbol} /></td>
                <td><span className="scan-state" data-state={row.status} title={rules[row.status]}>{row.status}</span></td>
                <td><ScanHistory row={row} dates={dates} /></td>
                {windows.map(n => (
                  <td key={n} title={dates.length < n ? 'Fewer than ' + n + ' completed scans' : undefined}>
                    {dates.length >= n ? <>{count(row, n)}<small> / {n}</small></> : '—'}
                  </td>
                ))}
                <td title={row.previous || 'First recorded match'}>{shortDate(row.previous)}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <div className="scan-footer">
        <span aria-live="polite">{visible.length ? start + 1 : 0}–{Math.min(start + size, visible.length)} of {visible.length}</span>
        <button disabled={!current} onClick={() => setPage(current - 1)}>Previous</button>
        <button disabled={start + size >= visible.length} onClick={() => setPage(current + 1)}>Next</button>
      </div>
    </>
  );
}

export default function Activity({ dashboard, children }) {
  const [tab, setTab] = useState('Matches');
  const alerts = dashboard?.recent_alerts || [];
  return (
    <section className="panel scan-activity">
      <div className="section-head">
        <h2>Screener activity</h2>
        <div className="switch" role="group" aria-label="Activity view">
          {['Matches', 'Breakouts', 'Scored hits', 'Alerts'].map(key => (
            <button key={key} aria-pressed={tab === key} onClick={() => setTab(key)}>{key}</button>
          ))}
        </div>
      </div>
      {tab === 'Matches' && <Matches activity={dashboard?.activity} />}
      {tab === 'Breakouts' && <BreakoutTracker data={dashboard?.breakouts} />}
      {tab === 'Scored hits' && children}
      {tab === 'Alerts' && (alerts.length ? <div className="scroll"><table className="ledger">
        <thead><tr><th>Stock</th><th>Alert</th><th>Time · IST</th></tr></thead>
        <tbody>{alerts.map((row, i) => (
          <tr key={i}>
            <td><StockLink symbol={row.stock} /></td>
            <td>{row.alert_type.replaceAll('_', ' ')}</td>
            <td>{row.time}</td>
          </tr>
        ))}</tbody>
      </table></div> : <p className="empty-state">{dashboard ? 'No recent alerts' : 'Alerts unavailable'}</p>)}
    </section>
  );
}
