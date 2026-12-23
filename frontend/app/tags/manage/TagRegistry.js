'use client';

import { useState } from 'react';
import Link from 'next/link';

const statuses = ['Active', 'Emerging', 'Inactive', 'Dormant', 'Archived', 'Merged', 'Unclassified'];

function reviewKey(label) {
  // Only suggest possible variants. Never merge records based on this key.
  return label.toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9]/g, '').replace(/s$/, '');
}

export default function TagRegistry({ data }) {
  const { items, sectors, fallback, unresolved } = data;
  const [parent, setParent] = useState('');
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('');
  const parents = Object.keys(sectors);
  const variants = new Map();
  for (const item of items) {
    if (item.merged_into) continue;
    const key = reviewKey(item.label);
    if (!variants.has(key)) variants.set(key, []);
    variants.get(key).push(item.label);
  }
  const similar = item => (variants.get(reviewKey(item.label)) || []).filter(name => name !== item.label);
  const counts = status => items.filter(item => item.status === status).length;
  const stats = [
    ['Master sectors', parents.length - 1], ['Tags', items.length],
    ['Active', counts('Active')], ['Emerging', counts('Emerging')],
    ['Archived', counts('Archived')], ['Stocks to classify', unresolved],
  ];
  const visible = items.filter(item =>
    (!parent || item.sectors[parent]) &&
    (!filter || (filter === 'Similar' ? !item.merged_into && similar(item).length : item.status === filter)) &&
    item.label.toLowerCase().includes(query.trim().toLowerCase())
  );
  const peak = Math.max(1, ...Object.values(sectors));
  return (
    <>
      <dl className="summary">
        {stats.map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value}</dd></div>)}
      </dl>
      <div className="registry">
        <section className="panel">
          <div className="section-head"><h2>Sector</h2><small>Stocks</small></div>
          <div className="sector-list">
            {['', ...parents].map(name =>
              <button key={name} aria-pressed={parent === name} onClick={() => setParent(name)}>
                <span>{name || 'All sectors'}{name === fallback && <small> · Fallback</small>}</span>
                <b>{name ? sectors[name] : Object.values(sectors).reduce((a, b) => a + b, 0)}</b>
                {name && <i style={{ width: (sectors[name] / peak * 100) + '%' }} />}
              </button>
            )}
          </div>
        </section>
        <section className="panel">
          <div className="section-head">
            <h2>{parent || 'All tags'} <small>· {visible.length}</small></h2>
            <div className="registry-controls">
              <input type="search" aria-label="Find a tag" placeholder="Find a tag" value={query} onChange={e => setQuery(e.target.value)} />
              <select aria-label="Review filter" value={filter} onChange={e => setFilter(e.target.value)}>
                <option value="">All statuses</option>
                <option value="Similar">Possible duplicates</option>
                {statuses.map(status => <option key={status}>{status}</option>)}
              </select>
            </div>
          </div>
          <p className="week">Active at 3 stocks. Empty tags go dormant after 30 days and archive after 90. They return when stocks rejoin.</p>
          <div className="scroll">
            <table className="ledger">
              <thead><tr><th>Tag</th><th>{parent ? 'In sector' : 'Stocks'}</th><th>Status</th><th>Review</th></tr></thead>
              <tbody>{visible.map(item => (
                <tr key={item.id}>
                  <td>
                    <Link href={`/tags/${encodeURIComponent(item.label)}`}>{item.label}</Link>
                    {!parent && <small>{Object.keys(item.sectors).join(' · ')}</small>}
                  </td>
                  <td>{parent ? item.sectors[parent] : item.stock_count}</td>
                  <td className={item.status === 'Active' ? 'text-green' : ''}>{item.status}</td>
                  <td>{item.merged_into ? '→ ' + item.merged_into : item.manual_archive ? 'Manual archive' :
                    similar(item).length ? 'Compare with ' + similar(item).join(', ') :
                    item.empty_since ? 'Empty since ' + item.empty_since : '—'}</td>
                </tr>
              ))}</tbody>
            </table>
            {!visible.length && <p className="waiting">No tags match this view.</p>}
          </div>
        </section>
      </div>
    </>
  );
}
