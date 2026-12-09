"use client";

import { useEffect, useRef, useState } from "react";
import { AlertTriangle, XCircle } from "lucide-react";

import { formatKRW, formatSignedPct, isValidKrxSymbol, krxColorClass } from "@/lib/format";
import type { OrderRecord, OrderRequestPayload, OrderSide, OrderType, SymbolInfo } from "@/lib/types";

interface OrderPanelProps {
  symbols: SymbolInfo[];
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  orders: OrderRecord[];
  killSwitchActive: boolean;
  errorMessage: string | null;
  onSubmitOrder: (payload: OrderRequestPayload) => Promise<void>;
  onCancelOrder: (orderId: string, symbol: string, quantity: number) => Promise<void>;
}

export function OrderPanel({
  symbols,
  selectedSymbol,
  onSelectSymbol,
  orders,
  killSwitchActive,
  errorMessage,
  onSubmitOrder,
  onCancelOrder,
}: OrderPanelProps) {
  const [symbolInput, setSymbolInput] = useState(selectedSymbol);
  const [side, setSide] = useState<OrderSide>("BUY");
  const [orderType, setOrderType] = useState<OrderType>("LIMIT");
  const [quantity, setQuantity] = useState("10");
  const [price, setPrice] = useState("72500");
  const [validationError, setValidationError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);

  const lastAutoSyncedSymbolRef = useRef<string | null>(null);

  useEffect(() => {
    setSymbolInput(selectedSymbol);
    const matched = symbols.find((s) => s.symbol === selectedSymbol);
    if (
      matched &&
      matched.quote.price > 0 &&
      lastAutoSyncedSymbolRef.current !== selectedSymbol
    ) {
      setPrice(String(Math.round(matched.quote.price)));
      lastAutoSyncedSymbolRef.current = selectedSymbol;
    }
  }, [selectedSymbol, symbols]);

  const handleOrderSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setValidationError(null);

    const normalized = symbolInput.trim();
    if (!isValidKrxSymbol(normalized)) {
      setValidationError("종목코드는 6자리 숫자(예: 005930)여야 합니다.");
      return;
    }

    const qtyNum = Number(quantity);
    if (!Number.isInteger(qtyNum) || qtyNum <= 0) {
      setValidationError("주문수량은 1주 이상의 정수여야 합니다.");
      return;
    }

    const priceNum = Number(price);
    if (orderType === "LIMIT" && (!Number.isFinite(priceNum) || priceNum < 1)) {
      setValidationError("지정가 주문에는 1원 이상의 주문단가가 필요합니다.");
      return;
    }

    setSubmitting(true);
    try {
      await onSubmitOrder({
        symbol: normalized,
        side,
        order_type: orderType,
        quantity: qtyNum,
        ...(orderType === "LIMIT" ? { price: priceNum } : {}),
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancel = async (orderId: string, symbol: string, orderQty: number) => {
    setCancellingOrderId(orderId);
    try {
      await onCancelOrder(orderId, symbol, orderQty);
    } finally {
      setCancellingOrderId(null);
    }
  };

  const trimmedSymbol = symbolInput.trim();
  const estimatedNotional =
    (Number(quantity) || 0) *
    (orderType === "LIMIT"
      ? Number(price) || 0
      : symbols.find((s) => s.symbol === trimmedSymbol)?.quote.price ?? (Number(price) || 0));

  return (
    <section className="space-y-4">
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <h2 className="mb-3 text-sm font-semibold text-slate-100">수동 주문 티켓</h2>

        <div className="mb-3 grid grid-cols-2 gap-1.5" role="group" aria-label="관심 종목 선택">
          {symbols.map((item) => (
            <button
              key={item.symbol}
              type="button"
              aria-pressed={selectedSymbol === item.symbol}
              onClick={() => onSelectSymbol(item.symbol)}
              className={`rounded-lg border px-2.5 py-1.5 text-left text-xs transition ${
                selectedSymbol === item.symbol
                  ? "border-emerald-500/60 bg-emerald-500/10 text-slate-100"
                  : "border-slate-800 bg-slate-950/50 text-slate-300 hover:border-slate-700"
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="font-semibold">{item.name}</span>
                <span className={krxColorClass(item.quote.change_pct)}>
                  {formatSignedPct(item.quote.change_pct)}
                </span>
              </div>
              <div className="mt-0.5 text-[11px] text-slate-400">
                {item.symbol} · {formatKRW(item.quote.price)}
              </div>
            </button>
          ))}
        </div>

        {(validationError || errorMessage) && (
          <div
            role="alert"
            className="mb-3 flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/10 p-2.5 text-xs text-red-300"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{validationError ?? errorMessage}</span>
          </div>
        )}

        <form onSubmit={handleOrderSubmit} className="space-y-3">
          <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-950 p-1" role="group" aria-label="매수 매도 구분">
            <button
              type="button"
              aria-pressed={side === "BUY"}
              onClick={() => setSide("BUY")}
              className={`rounded-md py-1.5 text-xs font-bold transition ${
                side === "BUY" ? "bg-red-600 text-white" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              매수 (BUY)
            </button>
            <button
              type="button"
              aria-pressed={side === "SELL"}
              onClick={() => setSide("SELL")}
              className={`rounded-md py-1.5 text-xs font-bold transition ${
                side === "SELL" ? "bg-blue-600 text-white" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              매도 (SELL)
            </button>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor="order-symbol" className="block text-[11px] text-slate-400">
                종목코드
              </label>
              <input
                id="order-symbol"
                name="symbol"
                aria-label="종목코드"
                value={symbolInput}
                onChange={(e) => setSymbolInput(e.target.value)}
                placeholder="005930"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="order-type" className="block text-[11px] text-slate-400">
                주문유형
              </label>
              <select
                id="order-type"
                name="order_type"
                aria-label="주문유형"
                value={orderType}
                onChange={(e) => setOrderType(e.target.value as OrderType)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none"
              >
                <option value="LIMIT">지정가 (LIMIT)</option>
                <option value="MARKET">시장가 (MARKET)</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor="order-qty" className="block text-[11px] text-slate-400">
                주문수량
              </label>
              <input
                id="order-qty"
                name="quantity"
                aria-label="주문수량"
                type="number"
                min="1"
                max="1000000"
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="order-price" className="block text-[11px] text-slate-400">
                주문단가
              </label>
              <input
                id="order-price"
                name="price"
                aria-label="주문단가"
                type="number"
                min="1"
                disabled={orderType === "MARKET"}
                value={price}
                onChange={(e) => setPrice(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 disabled:opacity-40 focus:border-emerald-500 focus:outline-none"
              />
            </div>
          </div>

          <div className="flex items-center justify-between rounded-lg bg-slate-950/70 px-3 py-2 text-xs">
            <span className="text-slate-400">예상 주문금액</span>
            <span className="font-semibold text-slate-100">
              {formatKRW(estimatedNotional)}
            </span>
          </div>

          <button
            type="submit"
            disabled={killSwitchActive || submitting}
            className={`w-full rounded-lg py-2 text-sm font-bold text-white transition disabled:opacity-40 ${
              side === "BUY"
                ? "bg-red-600 hover:bg-red-500"
                : "bg-blue-600 hover:bg-blue-500"
            }`}
          >
            {killSwitchActive ? "킬스위치 활성 (주문 차단)" : "주문 전송"}
          </button>
        </form>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <h3 className="mb-2.5 text-sm font-semibold text-slate-200">최근 주문 내역</h3>
        {orders.length === 0 ? (
          <p className="text-xs text-slate-500">아직 체결 또는 접수된 주문이 없습니다.</p>
        ) : (
          <div className="max-h-60 space-y-2 overflow-y-auto">
            {orders.slice(0, 15).map((order) => (
              <div
                key={order.order_id}
                className="flex items-center justify-between rounded-lg border border-slate-800/80 bg-slate-950/60 px-3 py-2 text-xs"
              >
                <div>
                  <span
                    className={`mr-1.5 font-bold ${
                      order.side === "BUY" ? "text-red-400" : "text-blue-400"
                    }`}
                  >
                    {order.side === "BUY" ? "매수" : "매도"}
                  </span>
                  <span className="font-medium text-slate-100">
                    {order.symbol_name || order.symbol}
                  </span>
                  <span className="ml-1.5 text-slate-400">
                    {order.quantity}주 ·{" "}
                    {formatKRW(order.filled_price || order.requested_price || 0)}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                    {order.status}
                  </span>
                  {order.status === "OPEN" && (
                    <button
                      type="button"
                      disabled={cancellingOrderId === order.order_id}
                      onClick={() =>
                        void handleCancel(order.order_id, order.symbol, order.quantity)
                      }
                      aria-label={`주문 ${order.order_id} 취소`}
                      className="text-slate-400 hover:text-red-400 disabled:opacity-40"
                    >
                      <XCircle className="h-4 w-4" aria-hidden="true" />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
