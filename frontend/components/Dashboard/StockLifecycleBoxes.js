'use client';

import { useState } from 'react';
import { shortDate, StockLink } from '@/components/Market';

export default function Activity({ dashboard }) {
  const [tab, setTab] = useState(dashboard?.recent_alerts?.length ? 'Alerts'
    : dashboard?.recently_added_stocks?.length ? 'Added'
    : dashboard?.dumped_stocks?.length ? 'Inactive' : 'Alerts');
  const groups = {
    Alerts: dashboard?.recent_alerts ?? [],
    Added: dashboard?.recently_added_stocks ?? [],
    Inactive: dashboard?.dumped_stocks ?? [],
  };
  const rows = groups[tab];
  return (
    <section className="panel">
      <div className="section-head">
        <h2>Activity</h2>
        <div className="switch">
          {Object.keys(groups).map(key => <button key={key} aria-pressed={tab === key} onClick={() => setTab(key)}>{key}</button>)}
        </div>
      </div>
      {rows.length ? <div className="scroll"><table className="ledger">
        <thead><tr><th>Stock</th><th>{tab === 'Alerts' ? 'Alert' : 'Status'}</th><th>{tab === 'Alerts' ? 'Time · IST' : tab === 'Added' ? 'Added' : 'Last seen'}</th></tr></thead>
        <tbody>{rows.map((row, i) => (
          <tr key={i}>
            <td><StockLink symbol={row.symbol || row.stock} /></td>
            <td>{row.alert_type?.replaceAll('_', ' ') || (tab === 'Inactive' ? 'Inactive' : row.status)}</td>
            <td>{row.time || shortDate(row.date)}</td>
          </tr>
        ))}</tbody>
      </table></div> : <p className="empty-state">{dashboard ? 'No recent activity' : 'Activity unavailable'}</p>}
    </section>
  );
}
