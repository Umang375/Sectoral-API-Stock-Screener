'use server';

import { getAllTags } from '@/lib/api';

export async function loadTagMatrix() {
  return getAllTags('All');
}
