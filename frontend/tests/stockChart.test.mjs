import test from 'node:test';
import assert from 'node:assert/strict';
import { buildStockChartData, formatDailyChange, formatRupee, formatTableVolume, formatVolume } from '../lib/stockChart.mjs';

test('chart formats the history API daily change consistently', () => {
  const data = buildStockChartData([
    { date: '2026-12-24', open: 1018.25, high: 1047.95, low: 1002.95,
      close: 1036.4, ltp: 1040, volume: 25523, change_pct: 2.2695875 },
    { date: '2026-12-23', close: 1013.4, change_pct: 1 },
  ]);
  assert.equal(formatDailyChange(data.latestBar.changePct), '+2.27%');
  assert.equal(data.dataMap.get('2026-12-23').changePct, 1);
  assert.equal(formatVolume(data.latestBar.volume), '25.52K');
  assert.equal(formatTableVolume(data.latestBar.volume), '25.5 K');
  assert.equal(formatRupee(1040), '₹1,040.00');
});

test('incomplete, duplicate and invalid rows keep series aligned', () => {
  const data = buildStockChartData([
    { date: '2026-12-22', ltp: 0 },
    { date: '2026-12-23', ltp: 100 },
    { date: '2026-12-23', ltp: 101 },
  ]);
  assert.deepEqual(data.candleData, [{ time: '2026-12-23' }]);
  assert.equal(data.lineData[0].value, 100);
  assert.equal(data.volumeData.length, 1);
  assert.equal(buildStockChartData([]).latestBar, null);
});

test('a gap never turns into a multi-session percentage', () => {
  const rows = [{ date: '2026-12-10', close: 100 }, { date: '2026-12-24', close: 110 }];
  assert.equal(formatDailyChange(buildStockChartData(rows).latestBar.changePct), '—');
  rows[1].change_pct = 1;
  assert.equal(formatDailyChange(buildStockChartData(rows).latestBar.changePct), '+1.00%');
});
