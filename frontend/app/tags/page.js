import Link from 'next/link';
import { getAllStocks, getAllTags } from '@/lib/api';
import SectorHeatmapTable from '@/components/SectorHeatmap/SectorHeatmapTable';
import { aggregateSectorsFromStocks } from '@/lib/heatmapUtils';

export const dynamic = 'force-dynamic';

export default async function TagsPage() {
  const [tags, stocks] = await Promise.allSettled([getAllTags(), getAllStocks()]);
  const sectors = aggregateSectorsFromStocks(stocks.value ?? []).filter(s => s.stock_count);
  return (
    <>
      <div className="page-head"><h1>Tags & sectors</h1><Link className="review-link" href="/tags/manage">Tag management →</Link></div>
      {!tags.value && <p role="alert">Tags unavailable</p>}
      {!stocks.value && <p role="alert">Sectors unavailable</p>}
      <SectorHeatmapTable tags={tags.value ?? []} sectors={sectors} pageSize={50} />
    </>
  );
}
