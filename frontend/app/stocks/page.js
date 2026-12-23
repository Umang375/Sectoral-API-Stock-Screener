import Link from 'next/link';
import { getAllStocks } from '@/lib/api';
import StockHeatmapTable from '@/components/SectorHeatmap/StockHeatmapTable';

export default async function StocksPage({ searchParams }) {
  const params = await searchParams;
  const query = typeof params.q === 'string' ? params.q : '';
  const sector = typeof params.sector === 'string' ? params.sector : '';
  const all = await getAllStocks().catch(() => null);
  const stocks = sector ? all?.filter(s => s.sector === sector) : all;
  return (
    <>
      <div className="page-head">
        <h1>{sector || 'Stocks'}</h1>
        {sector && <Link href="/stocks">All stocks →</Link>}
      </div>
      {stocks ? <StockHeatmapTable key={query + sector} initialQuery={query} stocks={stocks}
        title="Performance" subtitle="" /> : <p className="empty-state">Stock prices unavailable</p>}
    </>
  );
}
