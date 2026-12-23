import Link from 'next/link';
import { getTagCatalog } from '@/lib/api';
import TagRegistry from './TagRegistry';

export const dynamic = 'force-dynamic';

export default async function TagManagement() {
  const data = await getTagCatalog().catch(() => null);
  return (
    <>
      <div className="page-head">
        <h1>Tag management</h1>
        <Link className="review-link" href="/tags">Return to performance →</Link>
      </div>
      {data ? <TagRegistry data={data} /> : <p role="alert">Tag catalog unavailable</p>}
    </>
  );
}
