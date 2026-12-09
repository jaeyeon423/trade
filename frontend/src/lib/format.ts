export function formatKRW(value: number): string {
  if (!Number.isFinite(value)) return "-";
  const rounded = Math.round(value);
  return `${rounded.toLocaleString("ko-KR")}원`;
}

export function formatSignedKRW(value: number): string {
  if (!Number.isFinite(value)) return "-";
  const rounded = Math.round(value);
  const prefix = rounded > 0 ? "+" : "";
  return `${prefix}${rounded.toLocaleString("ko-KR")}원`;
}

export function formatSignedPct(value: number): string {
  if (!Number.isFinite(value)) return "-";
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${value.toFixed(2)}%`;
}

export function isValidKrxSymbol(symbol: string): boolean {
  return /^\d{6}$/.test(symbol.trim());
}

export function krxColorClass(value: number): string {
  if (!Number.isFinite(value)) return "text-slate-300";
  if (value > 0) return "text-red-400";
  if (value < 0) return "text-blue-400";
  return "text-slate-300";
}
