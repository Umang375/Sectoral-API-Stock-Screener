'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';

const pages = [['/', 'Overview'], ['/tags', 'Tags & sectors'], ['/stocks', 'Stocks']];

export default function Navigation() {
  const path = usePathname();
  return (
    <header className="mast">
      <div className="workspace">
        <Link className="brand" href="/">
          <svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true">
            <path fill="none" stroke="currentColor" strokeWidth="4" d="M3 26V13l8 7 9-11v14l9-13"/>
          </svg>
          Market Monitor
        </Link>
        <nav aria-label="Main">
          {pages.map(([url, title]) => (
            <Link key={url} href={url} aria-current={path === url || path.startsWith(url + '/') ? 'page' : undefined}>{title}</Link>
          ))}
        </nav>
        <form role="search" action="/stocks">
          <svg viewBox="0 0 24 24" width="17" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>
          </svg>
          <input type="search" aria-label="Find stocks by name, symbol or tag" name="q" placeholder="Find a stock or tag" />
        </form>
      </div>
    </header>
  );
}
