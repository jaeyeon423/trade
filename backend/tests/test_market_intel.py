import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi.testclient import TestClient

from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.experiment.manager import MockExperimentManager
from app.main import create_app
from app.market_intel.models import (
    GlobalIntelSnapshot,
    InvestorFlow,
    MacroIndicator,
    SymbolNewsSummary,
)
from app.market_intel.service import (
    GlobalMarketIntelService,
    evaluate_symbol_intel,
    score_headline,
)
from app.models.schemas import Candle, OrderRequest, OrderSide, OrderType
from app.strategies.news_catalyst import NewsCatalystStrategy

KST = ZoneInfo("Asia/Seoul")


def _yahoo_payload(closes: list[float]) -> bytes:
    return json.dumps(
        {
            "chart": {
                "result": [
                    {
                        "meta": {"regularMarketPrice": closes[-1]},
                        "indicators": {"quote": [{"close": closes}]},
                    }
                ]
            }
        }
    ).encode("utf-8")


def _rss_payload(titles: list[str]) -> bytes:
    items = "".join(
        f"<item><title>{t}</title><source>Reuters</source>"
        "<pubDate>Thu, 10 Dec 2026 00:00:00 GMT</pubDate></item>"
        for t in titles
    )
    return f"<rss><channel>{items}</channel></rss>".encode()


def test_headline_sentiment_scoring_handles_catalysts_and_contrast() -> None:
    bear_score, bear_kw = score_headline(
        "Tech Stocks Plunge After Fed Signals Rate Hike and New US Tariffs"
    )
    assert bear_score <= -0.6
    assert "rate hike" in bear_kw

    bull_score, bull_kw = score_headline(
        "Nvidia Surges to Record High on Strong Demand and AI Boom"
    )
    assert bull_score >= 0.7
    assert "ai boom" in bull_kw

    # Contrast headline should not be classified as severe panic
    mixed_score, _ = score_headline(
        "Wall Street Rises and Recovers Losses Despite Fed Rate Hike"
    )
    assert mixed_score > 0.0

    # Korean catalyst headlines & negation guard
    hynix_bear, hynix_kw = score_headline(
        "SK하이닉스 20조 자사주 매입 종료 임박·수출규제 우려"
    )
    assert hynix_bear <= -0.5
    assert "자사주 매입" not in hynix_kw
    assert "수출규제" in hynix_kw

    sec_bull, sec_kw = score_headline("삼성전자 어닝서프라이즈·HBM 수주 확대 기대")
    assert sec_bull >= 0.7
    assert "어닝서프라이즈" in sec_kw

    ko_contrast, _ = score_headline("코스피 관세 우려에도 반등 상승 마감")
    assert ko_contrast > 0.0


async def test_global_intel_service_regimes_and_graceful_fallback() -> None:
    # 1) RISK_OFF scenario (NASDAQ crash + high VIX + bearish tariffs RSS)
    def risk_off_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "finance.yahoo.com" in url:
            if "%5EVIX" in url:
                return httpx.Response(200, content=_yahoo_payload([22.0, 29.5]))
            if "KRW" in url:
                return httpx.Response(200, content=_yahoo_payload([1320.0, 1340.0]))
            return httpx.Response(200, content=_yahoo_payload([1000.0, 972.0]))
        return httpx.Response(
            200,
            content=_rss_payload(
                ["Semiconductor Stocks Tumble Amid Export Ban and Tariff Fears"]
            ),
        )

    client_off = httpx.AsyncClient(transport=httpx.MockTransport(risk_off_handler))
    svc_off = GlobalMarketIntelService(http_client=client_off, enabled=True)
    snap_off = await svc_off.get_snapshot()
    await client_off.aclose()
    assert snap_off.regime == "RISK_OFF"
    assert snap_off.buy_size_multiplier == 0.0
    assert snap_off.tighten_stops is True
    assert snap_off.degraded is False

    # 2) RISK_ON scenario (rally + low VIX + bullish headlines)
    def risk_on_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "finance.yahoo.com" in url:
            if "%5EVIX" in url:
                return httpx.Response(200, content=_yahoo_payload([15.5, 14.2]))
            if "KRW" in url:
                return httpx.Response(200, content=_yahoo_payload([1330.0, 1315.0]))
            return httpx.Response(200, content=_yahoo_payload([1000.0, 1020.0]))
        return httpx.Response(
            200,
            content=_rss_payload(["SK Hynix Rally Lifts Chipmakers on AI Boom Optimism"]),
        )

    client_on = httpx.AsyncClient(transport=httpx.MockTransport(risk_on_handler))
    svc_on = GlobalMarketIntelService(http_client=client_on, enabled=True)
    snap_on = await svc_on.get_snapshot()
    await client_on.aclose()
    assert snap_on.regime == "RISK_ON"
    assert snap_on.buy_size_multiplier == 1.15
    assert snap_on.tighten_stops is False
    assert len(snap_on.symbol_news) == 8
    assert snap_on.symbol_news["000660"].bias == "BULLISH"

    # 3) Network outage falls back gracefully without raising
    def err_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    client_err = httpx.AsyncClient(transport=httpx.MockTransport(err_handler))
    svc_err = GlobalMarketIntelService(http_client=client_err, enabled=True)
    snap_err = await svc_err.get_snapshot()
    await client_err.aclose()
    assert snap_err.degraded is True
    assert snap_err.regime == "NEUTRAL"


def test_symbol_intel_blocks_semiconductor_selloff_and_foreign_inst_outflow() -> None:
    caution_intel = GlobalIntelSnapshot(
        fetched_at="2026-12-10T00:00:00Z",
        macro_indicators=[
            MacroIndicator(
                symbol="^SOX",
                name="SOX 반도체",
                price=9000.0,
                change_1d_pct=-3.1,
                change_5d_pct=-4.0,
            )
        ],
        sector_scores={"semiconductor": -0.5, "auto": 0.1},
        combined_score=-0.2,
        regime="CAUTION",
        buy_size_multiplier=0.5,
        tighten_stops=True,
    )
    semi_decision = evaluate_symbol_intel(caution_intel, "005930")
    assert semi_decision.allow_buy is False
    assert semi_decision.stop_multiplier == 0.85

    auto_sell_flow = InvestorFlow(
        symbol="005380",
        date="2026-12-10",
        foreign_net_1d=-50_000,
        institution_net_1d=-30_000,
        foreign_net_3d=-120_000,
        institution_net_3d=-90_000,
        flow_score=-0.8,
        summary="동반 순매도",
    )
    auto_decision = evaluate_symbol_intel(caution_intel, "005380", flow=auto_sell_flow)
    assert auto_decision.allow_buy is False
    assert "동반 순매도" in auto_decision.reason

    risk_off_intel = caution_intel.model_copy(
        update={
            "regime": "RISK_OFF",
            "combined_score": -0.65,
            "buy_size_multiplier": 0.0,
            "tighten_stops": True,
        }
    )
    exit_decision = evaluate_symbol_intel(
        risk_off_intel, "005930", held_return_pct=-2.4
    )
    assert exit_decision.force_defensive_exit is True
    assert exit_decision.stop_multiplier == 0.75


async def test_kiwoom_get_investor_flow_parses_ka10059() -> None:
    def kiwoom_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/oauth2/token":
            return httpx.Response(
                200,
                json={"return_code": 0, "token": "mock-tok", "expires_dt": "20991231235959"},
            )
        assert path == "/api/dostk/stkinfo"
        assert request.headers.get("api-id") == "ka10059"
        return httpx.Response(
            200,
            json={
                "return_code": 0,
                "stk_invsr_orgn": [
                    {"dt": "20261209", "frgnr_invsr": "+120000", "orgn": "+45000"},
                    {"dt": "20261208", "frgnr_invsr": "+80000", "orgn": "+15000"},
                    {"dt": "20261207", "frgnr_invsr": "-10000", "orgn": "+5000"},
                ],
            },
        )

    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="k",
        kiwoom_secret_key="s",
    )
    async_client = httpx.AsyncClient(
        base_url="https://mockapi.kiwoom.com",
        transport=httpx.MockTransport(kiwoom_handler),
    )
    client = KiwoomRestClient(settings=settings, http_client=async_client)
    try:
        flow = await client.get_investor_flow("005930")
        assert flow is not None
        assert flow.foreign_net_1d == 120000.0
        assert flow.foreign_net_3d == 190000.0
        assert flow.institution_net_3d == 65000.0
        assert flow.flow_score == 0.8
    finally:
        await client.aclose()


async def test_experiment_trade_blocks_buys_and_exits_losing_positions_on_risk_off(
    tmp_path: Path,
) -> None:
    def risk_off_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "finance.yahoo.com" in url:
            if "%5EVIX" in url:
                return httpx.Response(200, content=_yahoo_payload([20.0, 31.0]))
            return httpx.Response(200, content=_yahoo_payload([1000.0, 965.0]))
        return httpx.Response(
            200,
            content=_rss_payload(["Stocks Plunge as Tariff and Rate Hike Fears Surge"]),
        )

    broker = PaperBroker(initial_cash=100_000_000.0)
    # Create an open losing position on 005930 (-4%) that should exit under RISK_OFF
    await broker.place_order(
        OrderRequest(symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10)
    )
    drop_px = round(broker._candles["005930"][-1].close * 0.96, 0)
    broker._candles["005930"][-1] = broker._candles["005930"][-1].model_copy(
        update={"close": drop_px, "low": drop_px}
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": drop_px})

    # Force breakout buy signal on 000660 that must be blocked by RISK_OFF (INTEL_BLOCKED)
    h_list = broker._candles["000660"]
    base_h = h_list[-2].close
    for i in range(-25, -1):
        h_list[i] = h_list[i].model_copy(
            update={"close": base_h * (1.0 + (i + 25) * 0.002), "open": base_h}
        )
    spike_h = round(h_list[-2].close * 1.07, 0)
    h_list[-1] = Candle(
        date=h_list[-1].date,
        open=h_list[-2].close,
        high=spike_h * 1.01,
        low=h_list[-2].close * 0.99,
        close=spike_h,
        volume=2_000_000,
    )
    broker._quotes["000660"] = broker._quotes["000660"].model_copy(update={"price": spike_h})

    intel_client = httpx.AsyncClient(transport=httpx.MockTransport(risk_off_handler))
    intel_svc = GlobalMarketIntelService(http_client=intel_client, enabled=True)
    settings = Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        blob_read_write_token="",
        blob_store_id="",
        initial_paper_cash=100_000_000.0,
        max_single_order_krw=10_000_000.0,
        max_daily_loss_pct=5.0,
        max_position_weight_pct=40.0,
    )
    mgr = MockExperimentManager(
        settings, base_dir=tmp_path, broker=broker, intel_service=intel_svc
    )
    try:
        res = await mgr.run_trade_session(
            now_kst=datetime(2026, 12, 10, 9, 20, tzinfo=KST)
        )
    finally:
        await intel_client.aclose()

    assert res["global_intel"]["regime"] == "RISK_OFF"
    samsung_act = next(a for a in res["actions"] if a["symbol"] == "005930")
    assert samsung_act["action"] in {"INTEL_RISK_EXIT", "STOP_LOSS", "TRAILING_STOP"}
    hynix_act = next(a for a in res["actions"] if a["symbol"] == "000660")
    assert hynix_act["action"] == "INTEL_BLOCKED"


def test_market_intel_api_endpoint() -> None:
    app = create_app(
        settings=Settings(broker_mode="paper", kiwoom_env="mock", live_trading_enabled=False),
        enable_background_ticks=False,
        enable_live_intel=False,
    )
    with TestClient(app) as client:
        resp = client.get("/api/v1/market-intel")
        assert resp.status_code == 200
        body = resp.json()
        assert body["regime"] == "NEUTRAL"
        assert body["buy_size_multiplier"] == 1.0


def test_news_catalyst_strategy_and_symbol_news_defensive_exit() -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    candles = broker._candles["000660"][-40:]
    import pandas as pd

    df = pd.DataFrame([c.model_dump() for c in candles])
    strat = NewsCatalystStrategy()

    # Neutral fallback when external intel is degraded
    degraded_intel = GlobalIntelSnapshot(fetched_at="2026-12-10T00:00:00Z", degraded=True)
    sig_deg, _, detail_deg = strat.evaluate_live_signal(df, degraded_intel, "000660")
    assert sig_deg in {-1, 0, 1}
    assert "기본 추세" in detail_deg

    # Bullish symbol news + foreign/inst inflow -> BUY (1)
    bull_intel = GlobalIntelSnapshot(
        fetched_at="2026-12-10T00:00:00Z",
        macro_indicators=[
            MacroIndicator(
                symbol="^SOX", name="SOX 반도체", price=9500.0, change_1d_pct=2.1, change_5d_pct=3.5
            )
        ],
        macro_score=0.45,
        news_score=0.4,
        sector_scores={"semiconductor": 0.45},
        symbol_news={
            "005930": SymbolNewsSummary(
                symbol="005930",
                name="삼성전자",
                sentiment_score=0.75,
                headline_count=3,
                bias="BULLISH",
                top_headline="삼성전자 어닝서프라이즈·HBM 수주 확대",
                top_source="뉴스",
            )
        },
        combined_score=0.43,
        regime="RISK_ON",
        buy_size_multiplier=1.15,
    )
    inflow = InvestorFlow(
        symbol="005930",
        date="2026-12-10",
        foreign_net_1d=120000.0,
        institution_net_1d=80000.0,
        foreign_net_3d=250000.0,
        institution_net_3d=140000.0,
        flow_score=0.8,
        summary="외인·기관 순매수",
    )
    sig_buy, score_buy, _ = strat.evaluate_live_signal(df, bull_intel, "005930", flow=inflow)
    assert sig_buy == 1
    assert score_buy >= 0.22

    # Severe bearish symbol news -> SELL (-1) + blocks buy + triggers defensive exit when losing
    bear_intel = GlobalIntelSnapshot(
        fetched_at="2026-12-10T00:00:00Z",
        macro_indicators=[
            MacroIndicator(
                symbol="^SOX",
                name="SOX 반도체",
                price=9000.0,
                change_1d_pct=-1.2,
                change_5d_pct=-2.0,
            )
        ],
        macro_score=-0.1,
        news_score=-0.2,
        sector_scores={"semiconductor": -0.25},
        symbol_news={
            "000660": SymbolNewsSummary(
                symbol="000660",
                name="SK하이닉스",
                sentiment_score=-0.75,
                headline_count=4,
                bias="BEARISH",
                top_headline="SK하이닉스 공장 철회 및 수출규제 우려",
                top_source="뉴스",
            )
        },
        combined_score=-0.15,
        regime="CAUTION",
        buy_size_multiplier=0.5,
        tighten_stops=True,
    )
    outflow = InvestorFlow(
        symbol="000660",
        date="2026-12-10",
        foreign_net_1d=-90000.0,
        institution_net_1d=-40000.0,
        foreign_net_3d=-220000.0,
        institution_net_3d=-110000.0,
        flow_score=-0.8,
        summary="동반 순매도",
    )
    sig_sell, score_sell, _ = strat.evaluate_live_signal(df, bear_intel, "000660", flow=outflow)
    assert sig_sell == -1
    assert score_sell <= -0.22

    dec = evaluate_symbol_intel(bear_intel, "000660", flow=outflow, held_return_pct=-1.3)
    assert dec.allow_buy is False
    assert dec.force_defensive_exit is True
    assert dec.symbol_news_score == -0.75

    # Strong semiconductor rebound (SOX +3.29% + non-negative news) or strong bullish symbol news
    # should allow reduced 0.5x entry instead of hard-blocking on 3d lagged dual net selling
    rebound_intel = bear_intel.model_copy(
        update={
            "regime": "CAUTION",
            "buy_size_multiplier": 0.5,
            "sector_scores": {"semiconductor": 0.15, "general": 0.05},
            "macro_indicators": [
                MacroIndicator(
                    symbol="^SOX",
                    name="SOX 반도체",
                    price=9228.0,
                    change_1d_pct=3.29,
                    change_5d_pct=-4.0,
                )
            ],
            "symbol_news": {
                "000660": SymbolNewsSummary(
                    symbol="000660",
                    name="SK하이닉스",
                    sentiment_score=0.05,
                    headline_count=2,
                    bias="NEUTRAL",
                )
            },
        }
    )
    rebound_dec = evaluate_symbol_intel(rebound_intel, "000660", flow=outflow)
    assert rebound_dec.allow_buy is True
    assert rebound_dec.size_multiplier == 0.25
    assert "후행 수급 매도·반등 촉매 비중 0.5x" in rebound_dec.reason


async def test_symbol_news_filters_off_target_and_brokerage_headlines() -> None:
    def rss_handler(request: httpx.Request) -> httpx.Response:
        q_url = str(request.url)
        if "finance.yahoo.com" in q_url:
            return httpx.Response(200, content=_yahoo_payload([100.0, 100.5]))
        if "%EC%B9%B4%EC%B9%B4%EC%98%A4" in q_url or "Kakao" in q_url:
            return httpx.Response(
                200,
                content=_rss_payload(
                    [
                        "작년 1257억서 올해 5166억으로 폭등…안철수, 안랩 주가 뛰자 재산도 급증",
                        "카카오 주가 3% 반등…AI 신사업 기대감",
                    ]
                ),
            )
        if "%EA%B8%B0%EC%95%84" in q_url or "Kia" in q_url:
            return httpx.Response(
                200,
                content=_rss_payload(
                    [
                        "주가 급락에 인재 이탈 막는다… 엔비디아, 신입사원에 주식 추가 지급",
                        "기아, 신형 전기차 판매 호조",
                    ]
                ),
            )
        if "%ED%98%84%EB%8C%80%EC%B0%A8" in q_url or "Hyundai" in q_url:
            return httpx.Response(
                200,
                content=_rss_payload(
                    [
                        "SK텔레콤, 순차입금 감소…목표가 상향-현대차",
                        "현대차증권, 코스피 전망 보고서 발표",
                        '현대차證 "SK텔레콤 목표가 상향"',
                        "현대차 전기차 수출 호조 지속",
                    ]
                ),
            )
        return httpx.Response(200, content=_rss_payload([]))

    client = httpx.AsyncClient(transport=httpx.MockTransport(rss_handler))
    svc = GlobalMarketIntelService(http_client=client, enabled=True)
    snap = await svc.get_snapshot()
    await client.aclose()

    kakao_news = snap.symbol_news["035720"]
    assert kakao_news.headline_count == 1
    assert "안랩" not in kakao_news.top_headline
    assert "카카오" in kakao_news.top_headline

    kia_news = snap.symbol_news["000270"]
    assert kia_news.headline_count == 1
    assert "엔비디아" not in kia_news.top_headline
    assert "기아" in kia_news.top_headline

    hyundai_news = snap.symbol_news["005380"]
    assert hyundai_news.headline_count == 1
    assert "SK텔레콤" not in hyundai_news.top_headline
    assert "현대차증권" not in hyundai_news.top_headline
    assert "현대차證" not in hyundai_news.top_headline
    assert "현대차 전기차" in hyundai_news.top_headline


def test_headline_lexicon_and_sector_word_boundaries() -> None:
    from app.market_intel.models import NewsHeadline

    stumble_sc, _ = score_headline(
        "South Korea Stocks Stumbled As Doubts Grew Around The AI Boom"
    )
    assert stumble_sc < 0.0

    truce_sc, _ = score_headline(
        "US Expects China Tariff Truce Extension and Cut Tariffs on Goods"
    )
    assert truce_sc >= 0.0

    faded_buyback_sc, faded_kw = score_headline(
        "하이닉스 자사주 매입 약발 끝 … 추가 악재 우려"
    )
    assert faded_buyback_sc < -0.2
    assert "자사주 매입" not in faded_kw

    ended_buyback_sc, ended_kw = score_headline(
        "KB금융, 7,000억 자사주 매입 끝냈다…연말 받침 하나 빠진다"
    )
    assert ended_buyback_sc <= 0.0
    assert "자사주 매입" not in ended_kw

    _, sec_scores = GlobalMarketIntelService._compute_news_scores(
        [
            NewsHeadline(
                title="Taiwan manufacturers report higher revenue level",
                source="Reuters",
                published_at="Wed, 16 Dec 2026 00:00:00 GMT",
                category="macro",
                sentiment_score=0.70,
            ),
            NewsHeadline(
                title="Domestic market stays muted",
                source="Reuters",
                published_at="Wed, 16 Dec 2026 00:00:00 GMT",
                category="macro",
                sentiment_score=-0.30,
            ),
        ]
    )
    # "ai" in Taiwan and "ev" in revenue/level must NOT inflate internet or auto sectors
    assert sec_scores["internet"] == sec_scores["bio"]
    assert sec_scores["auto"] == sec_scores["bio"]


def test_news_catalyst_keeps_symbol_news_and_flow_when_macro_degraded() -> None:
    import pandas as pd
    import pytest

    df = pd.DataFrame(
        {
            "date": [f"2026-12-{i:02d}" for i in range(1, 16)],
            "open": [100_000.0] * 15,
            "high": [101_000.0] * 15,
            "low": [99_000.0] * 15,
            "close": [100_000.0 + i * 300 for i in range(15)],
            "volume": [200_000] * 15,
        }
    )
    degraded_intel = GlobalIntelSnapshot(
        fetched_at="2026-12-16T00:00:00Z",
        regime="NEUTRAL",
        degraded=True,
        symbol_news={
            "000660": SymbolNewsSummary(
                symbol="000660",
                name="SK하이닉스",
                sentiment_score=0.55,
                headline_count=3,
                bias="BULLISH",
                top_headline="SK하이닉스 HBM 수주 확대",
            )
        },
    )
    flow = InvestorFlow(
        symbol="000660",
        date="2026-12-16",
        foreign_net_1d=100_000,
        institution_net_1d=50_000,
        foreign_net_3d=200_000,
        institution_net_3d=100_000,
        flow_score=0.80,
        summary="동반 순매수",
    )
    strat = NewsCatalystStrategy(buy_threshold=0.20)
    sig, comp, _detail, comps = strat.compute_live_components(
        df, degraded_intel, "000660", flow=flow
    )
    assert sig == 1
    assert comp >= 0.20
    assert comps["news"] == pytest.approx(0.55)
    assert comps["flow"] == pytest.approx(0.80)


async def test_investor_flow_score_blends_1d_inflection_and_3d_persistence() -> None:
    import pytest

    from app.market_intel.service import compute_investor_flow_score

    # Sustained dual buy & dual sell keep extreme scores
    buy_sc, _ = compute_investor_flow_score(100_000, 50_000, 250_000, 120_000)
    assert buy_sc == pytest.approx(0.80)
    sell_sc, _ = compute_investor_flow_score(-100_000, -50_000, -250_000, -120_000)
    assert sell_sc == pytest.approx(-0.80)

    # 3d dual sell flipped by 1d dual buy: 0.6*0.8 + 0.4*(-0.8) = +0.16
    flip_sc, flip_tag = compute_investor_flow_score(300_000, 150_000, -500_000, -200_000)
    assert flip_sc == pytest.approx(0.16)
    assert "전환" in flip_tag

    # KiwoomRestClient.get_investor_flow uses the blended 1d/3d score and summary
    def kiwoom_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200,
                json={"return_code": 0, "token": "mock-tok", "expires_dt": "20991231235959"},
            )
        return httpx.Response(
            200,
            json={
                "return_code": 0,
                "stk_invsr_orgn": [
                    {"dt": "20261218", "frgnr_invsr": "+300000", "orgn": "+150000"},
                    {"dt": "20261217", "frgnr_invsr": "-400000", "orgn": "-200000"},
                    {"dt": "20261216", "frgnr_invsr": "-400000", "orgn": "-150000"},
                ],
            },
        )

    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="k",
        kiwoom_secret_key="s",
    )
    async_client = httpx.AsyncClient(
        base_url="https://mockapi.kiwoom.com",
        transport=httpx.MockTransport(kiwoom_handler),
    )
    client = KiwoomRestClient(settings=settings, http_client=async_client)
    try:
        flow = await client.get_investor_flow("000660")
        assert flow is not None
        assert flow.flow_score == pytest.approx(0.16)
        assert "1일" in flow.summary
        assert "3일" in flow.summary
    finally:
        await client.aclose()

    # evaluate_symbol_intel does NOT hard-block 3d dual sell when 1d inst overrides foreign sell
    neutral_intel = GlobalIntelSnapshot(
        fetched_at="2026-12-18T00:00:00Z",
        regime="NEUTRAL",
        buy_size_multiplier=1.0,
    )
    inst_override_flow = InvestorFlow(
        symbol="000660",
        date="2026-12-18",
        foreign_net_1d=-20_000,
        institution_net_1d=90_000,
        foreign_net_3d=-200_000,
        institution_net_3d=-100_000,
        flow_score=-0.11,
        summary="1일 기관 매수 유입",
    )
    dec = evaluate_symbol_intel(neutral_intel, "000660", flow=inst_override_flow)
    assert dec.allow_buy is True

    # Symmetric check: 3d dual sell + 1d net negative (even if foreign slightly positive)
    # MUST still block buy when inst dumps harder than foreign buys.
    net_neg_flow = InvestorFlow(
        symbol="000660",
        date="2026-12-18",
        foreign_net_1d=50_000,
        institution_net_1d=-100_000,
        foreign_net_3d=-100_000,
        institution_net_3d=-100_000,
        flow_score=-0.53,
        summary="1일 순매도 우위",
    )
    dec_neg = evaluate_symbol_intel(neutral_intel, "000660", flow=net_neg_flow)
    assert dec_neg.allow_buy is False


async def test_vix_20_to_25_rebound_relief_classifies_neutral() -> None:
    def _build_handler(vix_prev: float, vix_cur: float, sox_pct: float, nq_pct: float, bear: bool):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "finance.yahoo.com" in url:
                if "%5EVIX" in url:
                    return httpx.Response(200, content=_yahoo_payload([vix_prev, vix_cur]))
                if "%5ESOX" in url:
                    return httpx.Response(
                        200, content=_yahoo_payload([1000.0, 1000.0 * (1.0 + sox_pct / 100.0)])
                    )
                if "%5EIXIC" in url:
                    return httpx.Response(
                        200, content=_yahoo_payload([1000.0, 1000.0 * (1.0 + nq_pct / 100.0)])
                    )
                if "KRW" in url:
                    return httpx.Response(200, content=_yahoo_payload([1330.0, 1325.0]))
                return httpx.Response(
                    200, content=_yahoo_payload([1000.0, 1000.0 if bear else 1010.0])
                )
            headline = (
                "Markets Trade Sideways Ahead of Jobs Data"
                if bear
                else "Chipmakers Rally Strongly on AI Boom Demand"
            )
            return httpx.Response(200, content=_rss_payload([headline]))

        return handler

    # Case 1: VIX 24.5 -> 22.8 (falling), SOX +5.5%, NASDAQ +1.8%, bullish news -> NEUTRAL relief
    c1 = httpx.AsyncClient(
        transport=httpx.MockTransport(_build_handler(24.5, 22.8, 5.5, 1.8, False))
    )
    snap1 = await GlobalMarketIntelService(http_client=c1, enabled=True).get_snapshot()
    await c1.aclose()
    assert snap1.regime == "NEUTRAL"
    assert snap1.buy_size_multiplier == 1.0
    assert snap1.tighten_stops is False

    # Case 2: VIX 26.0 (>= 25) stays CAUTION even with strong rally
    c2 = httpx.AsyncClient(
        transport=httpx.MockTransport(_build_handler(27.0, 26.0, 5.5, 1.8, False))
    )
    snap2 = await GlobalMarketIntelService(http_client=c2, enabled=True).get_snapshot()
    await c2.aclose()
    assert snap2.regime == "CAUTION"

    # Case 3: VIX 22.5 with flat/negative tape stays CAUTION
    c3 = httpx.AsyncClient(
        transport=httpx.MockTransport(_build_handler(23.0, 22.5, 0.2, 0.1, True))
    )
    snap3 = await GlobalMarketIntelService(http_client=c3, enabled=True).get_snapshot()
    await c3.aclose()
    assert snap3.regime == "CAUTION"


def test_headline_scoring_fixes_reclaims_higher_double_count_and_rate_drop() -> None:
    # Real 2026-12-24 headlines that previously mis-scored as -1.00 / -0.60 / -0.30
    sc1, _ = score_headline(
        "KOSPI Reclaims 5,200 Despite U.S. Export Curbs; Samsung Up 3%"
    )
    assert sc1 > 0.0

    sc2, _ = score_headline("Kospi closes higher despite U.S. chip curbs")
    assert sc2 > 0.0

    sc3, _ = score_headline(
        "Mortgage Rates Forecast For 2027: Experts Predict Whether Interest Rates Will Drop"
    )
    assert sc3 >= 0.0

    # Must not double-count overlapping "export curbs" + "curbs"
    sc4, kw4 = score_headline("New US Export Curbs Hit Chipmakers")
    assert "export curbs" in kw4
    assert "curbs" not in kw4
    assert sc4 == -0.7


def test_ai_chip_curbs_does_not_pollute_internet_sector() -> None:
    from app.market_intel.models import NewsHeadline

    _, sec_scores = GlobalMarketIntelService._compute_news_scores(
        [
            NewsHeadline(
                title="New AI Chip Curbs Expose the Strategic Folly of Trump's Tariffs",
                source="Bloomberg",
                published_at="Thu, 24 Dec 2026 00:00:00 GMT",
                category="macro",
                sentiment_score=-1.0,
            ),
            NewsHeadline(
                title="Naver and Kakao cloud revenue climbs on strong ad demand",
                source="Reuters",
                published_at="Thu, 24 Dec 2026 00:00:00 GMT",
                category="internet_tech",
                sentiment_score=0.65,
            ),
        ]
    )
    assert sec_scores["semiconductor"] < -0.5
    assert sec_scores["internet"] > 0.2


async def test_sector_etf_and_ewy_bridge_decouples_non_semi_sectors_from_sox_dip() -> None:
    # Mirrors real 2026-12-24 tape: SOX -2.9% while S&P +0.4%, EWY +0.2%,
    # NQ=F +1.3%, XLF +1.0%, XLV +1.0%, CARZ +0.8%, VIX 15.7
    def decoupled_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "finance.yahoo.com" in url:
            if "%5EVIX" in url:
                return httpx.Response(200, content=_yahoo_payload([17.0, 15.7]))
            if "%5ESOX" in url:
                return httpx.Response(200, content=_yahoo_payload([10000.0, 9710.0]))
            if "EWY" in url:
                return httpx.Response(200, content=_yahoo_payload([127.0, 127.3]))
            if "NQ%3DF" in url:
                return httpx.Response(200, content=_yahoo_payload([27800.0, 28160.0]))
            if "ES%3DF" in url:
                return httpx.Response(200, content=_yahoo_payload([7380.0, 7450.0]))
            if "XLF" in url:
                return httpx.Response(200, content=_yahoo_payload([55.0, 55.6]))
            if "XLV" in url:
                return httpx.Response(200, content=_yahoo_payload([178.0, 179.8]))
            if "CARZ" in url:
                return httpx.Response(200, content=_yahoo_payload([88.0, 88.7]))
            if "%5ETNX" in url:
                return httpx.Response(200, content=_yahoo_payload([5.0, 5.01]))
            if "KRW" in url:
                return httpx.Response(200, content=_yahoo_payload([1335.0, 1337.0]))
            return httpx.Response(200, content=_yahoo_payload([1000.0, 1004.0]))

        if "Nvidia" in url or "semiconductor" in url:
            return httpx.Response(
                200,
                content=_rss_payload(
                    ["Chipmakers Fall as New US Export Curbs Hit Semiconductor Stocks"]
                ),
            )
        # Include mortgage/NBA/Upbit noise + broad rebound headlines
        return httpx.Response(
            200,
            content=_rss_payload(
                [
                    "Mortgage Rates Forecast: Experts Predict Whether Interest Rates Will Drop",
                    "Kia Rookie Ladder: Mikel Brown Jr. rises to No. 4 - NBA.com",
                    "DIA Jumps 175% Ahead of Upbit's Korean Won Listing",
                    "KOSPI Reclaims 5,200 Despite U.S. Export Curbs; Samsung Up 3%",
                    "US Banks and Healthcare ETFs Advance on Resilient Growth",
                ]
            ),
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(decoupled_handler))
    svc = GlobalMarketIntelService(http_client=client, enabled=True)
    snap = await svc.get_snapshot()
    await client.aclose()

    symbols_fetched = {m.symbol for m in snap.macro_indicators}
    for required in ("EWY", "NQ=F", "ES=F", "^TNX", "XLF", "XLV", "CARZ"):
        assert required in symbols_fetched

    # Consumer mortgage, NBA sports, and Upbit crypto noise must be filtered out
    for h in snap.headlines:
        low = h.title.lower()
        assert "mortgage" not in low
        assert "rookie ladder" not in low
        assert "upbit" not in low

    # SOX dip + chip curbs hurt semiconductor, while XLF/XLV/CARZ + EWY keep others positive
    assert snap.sector_scores["semiconductor"] < -0.2
    assert snap.sector_scores["financial"] > 0.1
    assert snap.sector_scores["bio"] > 0.1
    assert snap.sector_scores["auto"] > 0.1

