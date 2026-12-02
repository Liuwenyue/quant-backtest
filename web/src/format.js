export function fmtPct(value, digits = 2) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const number = Number(value);
  const sign = number > 0 ? "+" : "";
  return `${sign}${number.toFixed(digits)}%`;
}

export function fmtWin(rate, wins, trades) {
  if (rate == null || trades == null) return "—";
  return `${(Number(rate) * 100).toFixed(1)}% (${wins}/${trades})`;
}

export function fmtNum(value, digits = 2) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  return Number(value).toFixed(digits);
}

export function fmtPrice(value) {
  return fmtNum(value, 2);
}

export function tone(value) {
  if (value == null || Number(value) === 0) return "";
  return Number(value) > 0 ? "pos" : "neg";
}
