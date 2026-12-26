export function formatRupee(val) {
  if (val == null || isNaN(val)) return '—';
  return '₹' + Number(val).toLocaleString('en-IN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function formatVolume(val) {
  return compactVolume(val, 2, 'K');
}

export function formatTableVolume(val) {
  return compactVolume(val, 1, ' K');
}

function compactVolume(val, digits, suffix) {
  if (val == null || isNaN(val)) return '—';
  const num = Number(val);
  if (num >= 10000000) return (num / 10000000).toFixed(2) + ' Cr';
  if (num >= 100000) return (num / 100000).toFixed(2) + ' L';
  if (num >= 1000) return (num / 1000).toFixed(digits) + suffix;
  return num.toLocaleString('en-IN');
}

// Keep all three series aligned, including sessions without a complete candle.
export function buildStockChartData(snapshots) {
  if (!Array.isArray(snapshots) || snapshots.length === 0) {
    return { candleData: [], lineData: [], volumeData: [], dataMap: new Map(), latestBar: null };
  }

  // Sort chronologically ascending
  const sorted = [...snapshots]
    .filter((s) => s.date)
    .sort((a, b) => (a.date > b.date ? 1 : a.date < b.date ? -1 : 0));

  const seenDates = new Set();
  const candles = [];
  const lines = [];
  const volumes = [];
  const map = new Map();

  let prevClose = null;

  for (const s of sorted) {
    const dateStr = typeof s.date === 'string' ? s.date.slice(0, 10) : s.date;
    if (seenDates.has(dateStr)) continue;
    const close = Number(s.close ?? s.ltp);
    if (!Number.isFinite(close) || close <= 0) continue;
    seenDates.add(dateStr);

    const [open, high, low] = [s.open, s.high, s.low].map(
      (value) => Number.isFinite(Number(value)) && Number(value) > 0 ? Number(value) : null
    );
    const complete = s.close != null && open != null && high != null && low != null &&
      high >= Math.max(open, close) && low <= Math.min(open, close);
    const vol = Number(s.volume ?? 0);

    const isUp = close >= (open ?? prevClose ?? close);

    // Screener percentages can refer to an intraday LTP, not the final close.
    const refBase = prevClose ?? open ?? close;
    const change = close - refBase;
    const closeChange = (change / refBase) * 100;
    const changePct = prevClose != null && s.close != null
      ? closeChange
      : (s.change_pct ?? closeChange);
    prevClose = close;

    const barItem = {
      time: dateStr,
      open,
      high,
      low,
      close,
      volume: vol,
      change,
      changePct,
    };

    candles.push(complete ? { time: dateStr, open, high, low, close } : { time: dateStr });

    lines.push({
      time: dateStr,
      value: close,
    });

    volumes.push({
      time: dateStr,
      value: vol,
      color: isUp ? 'rgba(16, 185, 129, 0.45)' : 'rgba(239, 68, 68, 0.45)',
    });

    map.set(dateStr, barItem);
  }

  const latest = candles.length ? map.get(candles.at(-1).time) : null;
  return {
    candleData: candles,
    lineData: lines,
    volumeData: volumes,
    dataMap: map,
    latestBar: latest,
  };
}
