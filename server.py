from __future__ import annotations

import json
import argparse
import os
import random
import re
import string
import threading
import time
from datetime import date, datetime, time as dtime, timezone, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
import websocket


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
START_DATE = date(2026, 6, 1)
HK_TZ = timezone(timedelta(hours=8))
UTC = timezone.utc
HK_MARKET_CLOSE_HK_TIME = dtime(hour=16, minute=10, tzinfo=HK_TZ)
HK_MARKET_CLOSE_UTC_TIME = dtime(hour=8, minute=10)
HK_NAV_FX_UTC_TIME = dtime(hour=7)

PAIRS = [
    {
        "id": "hynix",
        "name": "SK海力士",
        "etfCode": "07709",
        "etfLabel": "7709.HK",
        "etfName": "XL2CSOPHYNIX",
        "csopProductName": "CSOP SK Hynix Daily (2x) Leveraged Product",
        "stockCode": "000660",
        "stockLabel": "000660.KS",
        "stockName": "SK hynix",
        "useNxt": True,
    },
    {
        "id": "samsung",
        "name": "三星电子",
        "etfCode": "07747",
        "etfLabel": "7747.HK",
        "etfName": "XL2CSOPSMSN",
        "csopProductName": "CSOP Samsung Electronics Daily (2x) Leveraged Product",
        "stockCode": "005930",
        "stockLabel": "005930.KS",
        "stockName": "Samsung Electronics",
        "useNxt": True,
    },
]

HYNIX_ADR_RATIO = 10.0
HYNIX_ADR_SYMBOLS = ("NASDAQ:SKHYV", "NASDAQ:SKHY")

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
)

_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_CACHE_LOCK = threading.Lock()
_CACHE_REFRESHING = False
_HK_HISTORY_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_KR_HISTORY_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_HK_HISTORY_CACHE_AT: dict[str, float] = {}
_KR_HISTORY_CACHE_AT: dict[str, float] = {}
_FX_SERIES_CACHE: dict[str, Any] = {"at": 0.0, "meta": None, "points": None}
_USDHKD_SERIES_CACHE: dict[str, Any] = {"at": 0.0, "meta": None, "points": None}
_HYNIX_ADR_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_CSOP_NAV_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CSOP_HISTORY_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
HISTORY_CACHE_TTL_SECONDS = 900

HK_HISTORY_FALLBACK = {
    "07709": {
        "2026-05-29": (142.000, 137.650, 3.07),
        "2026-06-01": (141.800, 144.300, 4.83),
        "2026-06-02": (136.750, 139.050, -3.64),
        "2026-06-03": (144.600, 146.200, 5.14),
        "2026-06-04": (131.950, 132.500, -9.37),
        "2026-06-05": (112.650, 106.900, -19.32),
        "2026-06-08": (95.660, 98.600, -7.76),
        "2026-06-09": (99.940, 113.750, 15.37),
        "2026-06-10": (110.000, 98.340, -13.55),
    },
    "07747": {
        "2026-05-29": (170.100, 177.150, 11.80),
        "2026-06-01": (201.300, 218.600, 23.40),
        "2026-06-02": (222.700, 225.300, 3.06),
        "2026-06-03": (236.000, 238.500, 5.86),
        "2026-06-04": (225.000, 214.800, -9.94),
        "2026-06-05": (182.600, 185.900, -13.45),
        "2026-06-08": (159.950, 154.300, -17.00),
        "2026-06-09": (151.500, 168.800, 9.40),
        "2026-06-10": (156.850, 148.500, -12.03),
    },
}


def get_with_retry(url: str, **kwargs: Any) -> requests.Response:
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("Connection", "close")
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = SESSION.get(url, headers=headers, **kwargs)
            response.raise_for_status()
            return response
        except (requests.RequestException, requests.Timeout) as exc:
            last_error = exc
            time.sleep(0.45 * (attempt + 1))
    assert last_error is not None
    raise last_error


def post_json_with_retry(url: str, payload: dict[str, Any], **kwargs: Any) -> requests.Response:
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("Connection", "close")
    headers.setdefault("Content-Type", "application/json")
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = SESSION.post(url, data=json.dumps(payload), headers=headers, **kwargs)
            response.raise_for_status()
            return response
        except (requests.RequestException, requests.Timeout) as exc:
            last_error = exc
            time.sleep(0.45 * (attempt + 1))
    assert last_error is not None
    raise last_error


def parse_number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).replace(",", "").strip())


def date_key(value: date) -> str:
    return value.strftime("%Y-%m-%d")


def tv_frame(method: str, params: list[Any]) -> str:
    payload = json.dumps({"m": method, "p": params}, separators=(",", ":"))
    return f"~m~{len(payload)}~m~{payload}"


def parse_tv_frames(message: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    idx = 0
    while idx < len(message):
        marker = message.find("~m~", idx)
        if marker < 0:
            break
        length_start = marker + 3
        length_end = message.find("~m~", length_start)
        if length_end < 0:
            break
        try:
            length = int(message[length_start:length_end])
        except ValueError:
            idx = length_end + 3
            continue
        payload_start = length_end + 3
        payload = message[payload_start : payload_start + length]
        try:
            frames.append(json.loads(payload))
        except json.JSONDecodeError:
            pass
        idx = payload_start + length
    return frames


def fetch_tv_bars(
    symbol: str,
    interval: str = "1",
    count: int = 20000,
    session: str = "extended",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ws = websocket.create_connection(
        "wss://data.tradingview.com/socket.io/websocket",
        timeout=20,
        header=["Origin: https://www.tradingview.com"],
    )
    chart_session = "cs_" + "".join(random.choice(string.ascii_lowercase) for _ in range(12))
    symbol_payload = json.dumps(
        {"symbol": symbol, "adjustment": "splits", "session": session},
        separators=(",", ":"),
    )
    try:
        ws.send(tv_frame("set_auth_token", ["unauthorized_user_token"]))
        ws.send(tv_frame("chart_create_session", [chart_session, ""]))
        ws.send(tv_frame("resolve_symbol", [chart_session, "sym_1", "=" + symbol_payload]))
        ws.send(tv_frame("create_series", [chart_session, "series_1", "s1", "sym_1", interval, count, ""]))

        started = time.time()
        meta: dict[str, Any] = {}
        while time.time() - started < 30:
            for frame in parse_tv_frames(ws.recv()):
                method = frame.get("m")
                if method == "symbol_resolved":
                    meta = frame["p"][2]
                elif method == "timescale_update":
                    bars = frame["p"][1].get("series_1", {}).get("s", [])
                    return meta, bars
                elif method in {"symbol_error", "series_error"}:
                    raise RuntimeError(json.dumps(frame, ensure_ascii=False))
    finally:
        ws.close()
    raise TimeoutError(f"Timed out fetching {symbol}")


def merge_fx_points(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = {item["time"]: item for item in existing}
    for item in incoming:
        merged[item["time"]] = item
    return sorted(merged.values(), key=lambda item: item["time"])


def bars_to_fx_points(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    points: list[dict[str, Any]] = []
    for bar in bars:
        values = bar.get("v", [])
        if len(values) >= 5:
            points.append(
                {
                    "time": datetime.fromtimestamp(int(values[0]), UTC),
                    "close": float(values[4]),
                }
            )
    points.sort(key=lambda item: item["time"])
    return points


def build_fx_series_result(symbol: str, meta: dict[str, Any], points: list[dict[str, Any]]) -> dict[str, Any]:
    latest = points[-1]
    return {
        "source": meta.get("source2", {}).get("name") or meta.get("exchange") or "FX_IDC",
        "description": meta.get("description", symbol),
        "points": points,
        "latest": {
            "timeUtc": latest["time"],
            "timeHkt": latest["time"].astimezone(HK_TZ),
            "rate": latest["close"],
        },
    }


def fetch_fx_series_for_symbol(symbol: str, cache: dict[str, Any], refresh_live: bool = True) -> dict[str, Any]:
    now = time.time()
    cached_points = cache.get("points")
    cached_meta = cache.get("meta")
    if cached_points is None or now - float(cache.get("at") or 0) > 1800:
        meta, bars = fetch_tv_bars(symbol, "1", 20000)
        points = bars_to_fx_points(bars)
        cache.update({"at": now, "meta": meta, "points": points})
    else:
        meta = cached_meta
        points = cached_points
        if refresh_live:
            try:
                live_meta, live_bars = fetch_tv_bars(symbol, "1", 300)
                live_points = bars_to_fx_points(live_bars)
                if live_points:
                    meta = live_meta or meta
                    points = merge_fx_points(points, live_points)
                    cache.update({"at": now, "meta": meta, "points": points})
            except Exception:
                pass

    if not points:
        raise RuntimeError(f"No {symbol} bars returned from TradingView")
    return build_fx_series_result(symbol, meta or {}, points)


def fetch_fx_series() -> dict[str, Any]:
    return fetch_fx_series_for_symbol("FX_IDC:KRWHKD", _FX_SERIES_CACHE)


def fetch_usdhkd_series(refresh_live: bool = False) -> dict[str, Any]:
    return fetch_fx_series_for_symbol("FX_IDC:USDHKD", _USDHKD_SERIES_CACHE, refresh_live=refresh_live)


def us_eastern_offset_hours(moment_utc: datetime) -> int:
    """US Eastern offset (-4 EDT / -5 EST). DST: 2nd Sun of Mar 07:00 UTC to 1st Sun of Nov 06:00 UTC."""
    year = moment_utc.year

    def nth_sunday(month: int, nth: int) -> date:
        day = date(year, month, 1)
        offset = (6 - day.weekday()) % 7
        return day + timedelta(days=offset + 7 * (nth - 1))

    dst_start = datetime.combine(nth_sunday(3, 2), dtime(hour=7), UTC)
    dst_end = datetime.combine(nth_sunday(11, 1), dtime(hour=6), UTC)
    return -4 if dst_start <= moment_utc < dst_end else -5


def us_session_label(traded_at_utc: datetime) -> str:
    et = traded_at_utc.astimezone(timezone(timedelta(hours=us_eastern_offset_hours(traded_at_utc))))
    minutes = et.hour * 60 + et.minute
    if minutes < 4 * 60 or minutes >= 20 * 60:
        return "隔夜盘"
    if minutes < 9 * 60 + 30:
        return "盘前"
    if minutes < 16 * 60:
        return "盘中"
    return "盘后"


def fetch_yahoo_adr_quote(ticker: str) -> dict[str, Any]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    response = get_with_retry(
        url,
        params={"range": "1d", "interval": "1m", "includePrePost": "true"},
        timeout=15,
    )
    result = (((response.json().get("chart") or {}).get("result") or [{}])[0]) or {}
    meta = result.get("meta") or {}

    # Prefer the last traded 1m bar (covers pre/post market); fall back to regular price.
    price = None
    traded = None
    timestamps = result.get("timestamp") or []
    closes = (((result.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    for ts, close in zip(reversed(timestamps), reversed(closes)):
        if close is not None:
            price, traded = float(close), int(ts)
            break
    if price is None:
        price = meta.get("regularMarketPrice")
        traded = meta.get("regularMarketTime")
    if not price or not traded:
        raise RuntimeError(f"Yahoo quote missing price for {ticker}")

    traded_at = datetime.fromtimestamp(int(traded), UTC)
    return {
        "ticker": ticker,
        "symbol": f"YAHOO:{ticker}",
        "last": float(price),
        "timeUtc": traded_at,
        "timeHkt": traded_at.astimezone(HK_TZ),
        "session": us_session_label(traded_at),
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName") or "US",
        "source": "Yahoo Finance",
    }


def _tv_last_bar_quote(symbol: str, session: str) -> dict[str, Any]:
    meta, bars = fetch_tv_bars(symbol, "1", 300, session=session)
    valid_bars = [bar.get("v", []) for bar in bars if len(bar.get("v", [])) >= 5]
    if not valid_bars:
        raise RuntimeError("no price bars")
    values = valid_bars[-1]
    traded_at = datetime.fromtimestamp(int(values[0]), UTC)
    return {
        "ticker": symbol.split(":", 1)[-1],
        "symbol": symbol,
        "last": float(values[4]),
        "timeUtc": traded_at,
        "timeHkt": traded_at.astimezone(HK_TZ),
        "session": us_session_label(traded_at),
        "exchange": meta.get("exchange") or symbol.split(":", 1)[0],
        "source": meta.get("source2", {}).get("name") or meta.get("exchange") or "TradingView",
    }


def fetch_hynix_adr_quote() -> dict[str, Any]:
    now = time.time()
    cached = _HYNIX_ADR_CACHE.get("data")
    if cached and now - float(_HYNIX_ADR_CACHE.get("at") or 0) < 30:
        return cached

    errors: list[str] = []
    for symbol in HYNIX_ADR_SYMBOLS:
        # "extended" covers pre/regular/post market (Cboe One consolidated feed);
        # "24h" additionally covers the overnight session (20:00-04:00 ET) but
        # uses a thinner feed, so it only wins when its last bar is strictly newer.
        quotes: list[dict[str, Any]] = []
        for session in ("extended", "24h"):
            for attempt in range(2):
                try:
                    quotes.append(_tv_last_bar_quote(symbol, session))
                    break
                except Exception as exc:
                    errors.append(f"{symbol}[{session}]: {exc}")
        if quotes:
            result = max(quotes, key=lambda item: item["timeUtc"])
            _HYNIX_ADR_CACHE.update({"at": now, "data": result})
            return result

    for symbol in HYNIX_ADR_SYMBOLS:
        ticker = symbol.split(":", 1)[-1]
        try:
            result = fetch_yahoo_adr_quote(ticker)
            _HYNIX_ADR_CACHE.update({"at": now, "data": result})
            return result
        except Exception as exc:
            errors.append(f"yahoo {ticker}: {exc}")

    if cached:
        return cached
    raise RuntimeError("; ".join(errors))


def nearest_fx_at_or_before_time(points: list[dict[str, Any]], target_date: date, target_utc_time: dtime) -> dict[str, Any]:
    target = datetime.combine(target_date, target_utc_time, UTC)
    before = [item for item in points if item["time"] <= target]
    if before:
        picked = before[-1]
    else:
        after = [item for item in points if item["time"] >= target]
        if not after:
            raise RuntimeError(f"No FX data around {target_date}")
        picked = after[0]
    return {
        "rate": picked["close"],
        "timeUtc": picked["time"],
        "timeHkt": picked["time"].astimezone(HK_TZ),
        "gapMinutes": round((target - picked["time"]).total_seconds() / 60, 1),
    }


def nearest_fx_at_or_before(points: list[dict[str, Any]], target_date: date) -> dict[str, Any]:
    return nearest_fx_at_or_before_time(points, target_date, HK_MARKET_CLOSE_UTC_TIME)


def nav_usdhkd_at_or_before(points: list[dict[str, Any]], target_date: date) -> dict[str, Any]:
    return nearest_fx_at_or_before_time(points, target_date, HK_NAV_FX_UTC_TIME)


def fx_for_live_snapshot(fx: dict[str, Any], now_hk: datetime) -> dict[str, Any]:
    if now_hk.timetz() < HK_MARKET_CLOSE_HK_TIME:
        latest = fx["latest"]
        return {
            "rate": latest["rate"],
            "timeUtc": latest["timeUtc"],
            "timeHkt": latest["timeHkt"],
            "mode": "realtime",
        }
    fixed = nearest_fx_at_or_before(fx["points"], now_hk.date())
    fixed["mode"] = "fixed_hk_close"
    return fixed


def realtime_fx_snapshot(fx: dict[str, Any]) -> dict[str, Any]:
    latest = fx["latest"]
    return {
        "rate": latest["rate"],
        "timeUtc": latest["timeUtc"],
        "timeHkt": latest["timeHkt"],
        "mode": "realtime",
    }


def fetch_hk_history(code: str, beg: date, end: date) -> dict[str, dict[str, Any]]:
    now = time.time()
    cached = _HK_HISTORY_CACHE.get(code)
    if cached and now - _HK_HISTORY_CACHE_AT.get(code, 0.0) < HISTORY_CACHE_TTL_SECONDS:
        return filter_history_rows(cached, beg, end)

    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": f"116.{code}",
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "101",
        "fqt": "0",
        "beg": beg.strftime("%Y%m%d"),
        "end": end.strftime("%Y%m%d"),
    }
    try:
        response = get_with_retry(url, params=params, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=15)
        payload = response.json()
        klines = payload.get("data", {}).get("klines") or []
        rows: dict[str, dict[str, Any]] = {}
        for line in klines:
            fields = line.split(",")
            if len(fields) < 9:
                continue
            rows[fields[0]] = {
                "date": fields[0],
                "open": parse_number(fields[1]),
                "close": parse_number(fields[2]),
                "high": parse_number(fields[3]),
                "low": parse_number(fields[4]),
                "volume": parse_number(fields[5]),
                "amount": parse_number(fields[6]),
                "changePct": parse_number(fields[8]),
            }
        if rows:
            merged = dict(cached or {})
            merged.update(rows)
            _HK_HISTORY_CACHE[code] = merged
            _HK_HISTORY_CACHE_AT[code] = now
            return filter_history_rows(merged, beg, end)
    except Exception:
        if cached:
            return filter_history_rows(cached, beg, end)

    try:
        rows = fetch_hk_history_tv(code)
        if rows:
            merged = dict(cached or {})
            merged.update(rows)
            _HK_HISTORY_CACHE[code] = merged
            _HK_HISTORY_CACHE_AT[code] = now
            return filter_history_rows(merged, beg, end)
    except Exception:
        pass

    fallback = HK_HISTORY_FALLBACK.get(code, {})
    rows = {}
    for day, (open_price, close_price, change_pct) in fallback.items():
        parsed_day = datetime.strptime(day, "%Y-%m-%d").date()
        if beg <= parsed_day <= end:
            rows[day] = {
                "date": day,
                "open": open_price,
                "close": close_price,
                "high": max(open_price, close_price),
                "low": min(open_price, close_price),
                "volume": 0.0,
                "amount": 0.0,
                "changePct": change_pct,
            }
    if rows:
        merged = dict(cached or {})
        merged.update(rows)
        _HK_HISTORY_CACHE[code] = merged
        _HK_HISTORY_CACHE_AT[code] = now
        return filter_history_rows(merged, beg, end)
    raise RuntimeError(f"No HK history available for {code}")


def fetch_hk_history_tv(code: str) -> dict[str, dict[str, Any]]:
    """Daily bars for an HK-listed code via TradingView (fallback for eastmoney)."""
    symbol = f"HKEX:{int(code)}"
    _, bars = fetch_tv_bars(symbol, "1D", 60, session="regular")
    rows: dict[str, dict[str, Any]] = {}
    prev_close: float | None = None
    for bar in bars:
        values = bar.get("v", [])
        if len(values) < 5:
            continue
        day = date_key(datetime.fromtimestamp(int(values[0]), UTC).date())
        close = float(values[4])
        rows[day] = {
            "date": day,
            "open": float(values[1]),
            "close": close,
            "high": float(values[2]),
            "low": float(values[3]),
            "volume": float(values[5]) if len(values) > 5 else 0.0,
            "amount": 0.0,
            "changePct": (close / prev_close - 1) * 100 if prev_close else 0.0,
        }
        prev_close = close
    return rows


def fetch_hk_realtime(code: str) -> dict[str, Any]:
    url = f"https://hq.sinajs.cn/list=rt_hk{code}"
    response = get_with_retry(url, headers={"Referer": "https://finance.sina.com.cn/"}, timeout=10)
    text = response.content.decode("gb18030", errors="replace")
    match = re.search(r'"([^"]*)"', text)
    if not match:
        raise RuntimeError(f"No realtime HK quote for {code}")
    fields = match.group(1).split(",")
    if len(fields) < 19:
        raise RuntimeError(f"Unexpected HK quote shape for {code}: {text[:120]}")
    return {
        "name": fields[0],
        "open": parse_number(fields[2]),
        "prevClose": parse_number(fields[3]),
        "high": parse_number(fields[4]),
        "low": parse_number(fields[5]),
        "last": parse_number(fields[6]),
        "change": parse_number(fields[7]),
        "changePct": parse_number(fields[8]),
        "bid": parse_number(fields[9]),
        "ask": parse_number(fields[10]),
        "amount": parse_number(fields[11]),
        "volume": parse_number(fields[12]),
        "date": fields[17],
        "time": fields[18],
        "timeHkt": f"{fields[17].replace('/', '-')} {fields[18]}",
    }


def fetch_kr_history(code: str) -> dict[str, dict[str, Any]]:
    now = time.time()
    cached = _KR_HISTORY_CACHE.get(code)
    if cached and now - _KR_HISTORY_CACHE_AT.get(code, 0.0) < HISTORY_CACHE_TTL_SECONDS:
        return cached
    url = f"https://m.stock.naver.com/api/stock/{code}/price"
    try:
        response = get_with_retry(
            url,
            params={"pageSize": 60},
            headers={"Referer": f"https://m.stock.naver.com/domestic/stock/{code}/total"},
            timeout=15,
        )
    except Exception:
        if cached:
            return cached
        raise
    rows: dict[str, dict[str, Any]] = {}
    for item in response.json():
        day = item.get("localTradedAt")
        if not day:
            continue
        rows[day] = {
            "date": day,
            "close": parse_number(item.get("closePrice")),
            "open": parse_number(item.get("openPrice")),
            "high": parse_number(item.get("highPrice")),
            "low": parse_number(item.get("lowPrice")),
            "changePct": parse_number(item.get("fluctuationsRatio")),
        }
    if rows:
        _KR_HISTORY_CACHE[code] = rows
        _KR_HISTORY_CACHE_AT[code] = now
    return rows


def fetch_kr_realtime(code: str, use_nxt: bool = False) -> dict[str, Any]:
    url = f"https://polling.finance.naver.com/api/realtime/domestic/stock/{code}"
    response = get_with_retry(
        url,
        headers={"Referer": f"https://m.stock.naver.com/domestic/stock/{code}/total"},
        timeout=10,
    )
    data = response.json().get("datas") or []
    if not data:
        raise RuntimeError(f"No realtime KR quote for {code}")
    item = data[0]
    exchange = item.get("stockExchangeType") or {}
    quote = {
        "name": item.get("stockName", code),
        "last": parse_number(item.get("closePrice")),
        "change": parse_number(item.get("compareToPreviousClosePrice")),
        "changePct": parse_number(item.get("fluctuationsRatio")),
        "open": parse_number(item.get("openPrice")),
        "high": parse_number(item.get("highPrice")),
        "low": parse_number(item.get("lowPrice")),
        "volume": item.get("accumulatedTradingVolume"),
        "marketStatus": item.get("marketStatus"),
        "timeKst": item.get("localTradedAt"),
        "delayTime": exchange.get("delayTime"),
        "priceSource": "KRX",
    }

    if use_nxt:
        over = item.get("overMarketPriceInfo") or {}
        over_price = parse_number(over.get("overPrice"))
        over_time = over.get("localTradedAt") or ""
        krx_time = item.get("localTradedAt") or ""
        # Naver's overMarketPriceInfo carries the NXT session (trades until 20:00 KST);
        # use it whenever it has a fresher trade than the KRX quote.
        if over_price > 0 and over_time > krx_time:
            quote.update(
                {
                    "last": over_price,
                    "change": parse_number(over.get("compareToPreviousClosePrice")),
                    "changePct": parse_number(over.get("fluctuationsRatio")),
                    "timeKst": over_time,
                    "marketStatus": over.get("overMarketStatus") or quote["marketStatus"],
                    "priceSource": "NXT",
                    "nxtSessionType": over.get("tradingSessionType"),
                    "krxClose": quote["last"],
                }
            )
    return quote


def carried_close(history: dict[str, dict[str, Any]], day: date) -> tuple[float, str]:
    key = date_key(day)
    if key in history:
        return history[key]["close"], key
    candidates = sorted(item for item in history if item <= key)
    if not candidates:
        raise RuntimeError(f"No carried close available for {key}")
    picked = candidates[-1]
    return history[picked]["close"], picked


def pct(value: float) -> float:
    return value * 100.0


def filter_history_rows(
    rows: dict[str, dict[str, Any]],
    beg: date,
    end: date,
) -> dict[str, dict[str, Any]]:
    return {
        day: row
        for day, row in rows.items()
        if beg <= datetime.strptime(day, "%Y-%m-%d").date() <= end
    }


def fetch_csop_nav(product_name: str, etf_label: str) -> dict[str, Any]:
    cache_key = f"{product_name}:{etf_label}"
    now = time.time()
    cached = _CSOP_NAV_CACHE.get(cache_key)
    if cached and now - cached[0] < 300:
        return cached[1]

    response = post_json_with_retry(
        "https://website-api.csopasset.com/cmsApi/NAV/product",
        {"productName": product_name},
        headers={
            "Accept": "application/json,text/plain,*/*",
            "Origin": "https://www.csopasset.com",
            "Referer": "https://www.csopasset.com/",
        },
        timeout=20,
    )
    payload = response.json()
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("data") or payload.get("value") or []
    else:
        rows = []

    ticker = etf_label.replace(".", " ").replace("HK", "HK")
    hkd_rows = [
        row
        for row in rows
        if str(row.get("Currency", "")).upper() == "HKD" and str(row.get("Ticker", "")).replace(".", " ") == ticker
    ]
    if not hkd_rows:
        hkd_rows = [row for row in rows if str(row.get("Currency", "")).upper() == "HKD"]
    if not hkd_rows:
        raise RuntimeError(f"No HKD CSOP NAV row for {product_name}")

    row = hkd_rows[0]
    nav = parse_number(row.get("NAV"))
    close_price = parse_number(row.get("closePrice"))
    if nav <= 0 or close_price <= 0:
        raise RuntimeError(f"Invalid CSOP NAV row for {product_name}: {row}")

    result = {
        "date": row.get("HstDateFormat"),
        "dateLabel": row.get("HstDateTc") or row.get("HstDate"),
        "navHkd": nav,
        "closePriceHkd": close_price,
        "premiumPct": pct(close_price / nav - 1),
        "navChange": row.get("NAVChange"),
        "closePriceChange": row.get("cloesePriceChange") or row.get("closePriceChange"),
        "source": "CSOP",
    }
    _CSOP_NAV_CACHE[cache_key] = (now, result)
    return result


def parse_csop_history_date(row: dict[str, Any]) -> date:
    hst_date = row.get("HstDate")
    if hst_date:
        for fmt in ("%d %b,%Y", "%d-%b-%Y"):
            try:
                return datetime.strptime(str(hst_date), fmt).date()
            except ValueError:
                pass
    hst_date2 = row.get("HstDate2")
    if hst_date2:
        match = re.search(r"(\d{4})年(\d{2})月(\d{2})日", str(hst_date2))
        if match:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    raise RuntimeError(f"Cannot parse CSOP history date: {row}")


def fetch_csop_nav_history(
    product_name: str,
    etf_label: str,
    beg: date,
    end: date,
    usdhkd_fx: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    cache_key = f"{product_name}:{etf_label}:{date_key(beg)}:{date_key(end)}"
    now = time.time()
    cached = _CSOP_HISTORY_CACHE.get(cache_key)
    if cached and now - cached[0] < 300:
        return cached[1]

    response = post_json_with_retry(
        "https://website-api.csopasset.com/cmsApi/performanceView/product",
        {
            "productName": product_name,
            "beginDate": beg.strftime("%Y%m%d"),
            "endDate": end.strftime("%Y%m%d"),
        },
        headers={
            "Accept": "application/json,text/plain,*/*",
            "Origin": "https://www.csopasset.com",
            "Referer": "https://www.csopasset.com/",
        },
        timeout=20,
    )
    payload = response.json()
    nav_groups = ((payload.get("data") or {}).get("NAV") or []) if isinstance(payload, dict) else []
    nav_rows = nav_groups[0] if nav_groups else []
    history: dict[str, dict[str, Any]] = {}
    for row in nav_rows:
        day = parse_csop_history_date(row)
        currency = str(row.get("Currency", "")).upper()
        nav = parse_number(row.get("NAV"))
        if nav <= 0:
            continue
        if currency == "HKD":
            nav_hkd = nav
            nav_fx = None
            source = "CSOP官方NAV"
        elif currency == "USD":
            nav_fx = nav_usdhkd_at_or_before(usdhkd_fx["points"], day)
            nav_hkd = nav * nav_fx["rate"]
            source = "CSOP官方NAV(USD换算)"
        else:
            continue
        history[date_key(day)] = {
            "date": date_key(day),
            "navHkd": nav_hkd,
            "navOriginal": nav,
            "currency": currency,
            "navFx": nav_fx,
            "closePriceHkd": None,
            "source": source,
        }

    try:
        latest = fetch_csop_nav(product_name, etf_label)
        latest_day = datetime.strptime(latest["date"], "%Y-%m-%d").date()
        if beg <= latest_day <= end:
            history[latest["date"]] = {
                "date": latest["date"],
                "navHkd": latest["navHkd"],
                "navOriginal": latest["navHkd"],
                "currency": "HKD",
                "navFx": None,
                "closePriceHkd": latest["closePriceHkd"],
                "source": "CSOP官方NAV",
            }
    except Exception:
        pass

    _CSOP_HISTORY_CACHE[cache_key] = (now, history)
    return history


def trading_days_from_history(history: dict[str, dict[str, Any]]) -> list[date]:
    return sorted(datetime.strptime(day, "%Y-%m-%d").date() for day in history)


def prior_trading_day(days: list[date], day: date) -> date | None:
    candidates = [candidate for candidate in days if candidate < day]
    return candidates[-1] if candidates else None


def roll_base_row_for_kr_only_days(
    base_row: dict[str, Any],
    kr_history: dict[str, dict[str, Any]],
    today_hk: date,
) -> dict[str, Any]:
    base_day = datetime.strptime(base_row["date"], "%Y-%m-%d").date()
    rolled = dict(base_row)
    rolled_days: list[dict[str, Any]] = []

    for key in sorted(kr_history):
        day = datetime.strptime(key, "%Y-%m-%d").date()
        if not (base_day < day < today_hk):
            continue
        row = kr_history[key]
        stock_return_pct = row.get("changePct")
        if stock_return_pct is None:
            continue
        underlying_double_pct = 2 * float(stock_return_pct)
        rolled["navHkd"] = rolled["navHkd"] * (1 + underlying_double_pct / 100)
        rolled["premiumPct"] = pct(rolled["etfPrice"] / rolled["navHkd"] - 1)
        rolled["stockPrice"] = row["close"]
        rolled["stockDateUsed"] = key
        rolled["date"] = key
        rolled_days.append(
            {
                "date": key,
                "stockReturnPct": float(stock_return_pct),
                "underlyingDoubleReturnPct": underlying_double_pct,
            }
        )

    if rolled_days:
        rolled["rolledFromDate"] = base_row["date"]
        rolled["rolledDays"] = rolled_days
    return rolled


def estimate_row_from_previous(
    day: date,
    etf_price: float,
    stock_price: float,
    fx_row: dict[str, Any],
    previous_row: dict[str, Any],
    stock_return_pct_override: float | None = None,
) -> dict[str, Any]:
    if stock_return_pct_override is None:
        underlying_ret = (stock_price * fx_row["rate"]) / (
            previous_row["stockPrice"] * previous_row["fx"]
        ) - 1
        underlying_source = "base_hkd"
    else:
        underlying_ret = stock_return_pct_override / 100.0
        underlying_source = "quote_change"
    market_ret = etf_price / previous_row["etfPrice"] - 1
    underlying_double_pct = 2 * pct(underlying_ret)
    market_return_pct = pct(market_ret)
    nav_hkd = previous_row["navHkd"] * (1 + 2 * underlying_ret)
    premium_pct = pct(etf_price / nav_hkd - 1)
    return {
        "date": date_key(day),
        "type": "estimated",
        "etfPrice": etf_price,
        "navHkd": nav_hkd,
        "stockPrice": stock_price,
        "fx": fx_row["rate"],
        "fxTimeHkt": fx_row["timeHkt"].strftime("%H:%M:%S" if fx_row.get("mode") == "realtime" else "%H:%M"),
        "fxMode": fx_row.get("mode") or "fixed_hk_close",
        "premiumPct": premium_pct,
        "marketReturnPct": market_return_pct,
        "basePremiumPct": previous_row["premiumPct"],
        "marketReturnWithBasePremiumPct": market_return_pct + previous_row["premiumPct"],
        "underlyingDoubleReturnPct": underlying_double_pct,
        "underlyingHkdReturnPct": pct(underlying_ret),
        "underlyingReturnSource": underlying_source,
        "source": "估算",
    }


def compute_pair(
    pair: dict[str, str],
    fx: dict[str, Any],
    usdhkd_fx: dict[str, Any],
    today_hk: date,
    realtime_fx: dict[str, Any],
) -> dict[str, Any]:
    beg = today_hk - timedelta(days=18)
    end = today_hk
    hk_history = fetch_hk_history(pair["etfCode"], beg, end)
    kr_history = fetch_kr_history(pair["stockCode"])
    hk_live = fetch_hk_realtime(pair["etfCode"])
    kr_live = fetch_kr_realtime(pair["stockCode"], use_nxt=bool(pair.get("useNxt")))

    nav_history = fetch_csop_nav_history(pair["csopProductName"], pair["etfLabel"], beg, end, usdhkd_fx)
    hk_days = trading_days_from_history(hk_history)
    nav_days = trading_days_from_history(nav_history)
    completed_days = sorted(
        set(day for day in hk_days if day < today_hk)
        | set(
            day
            for day in nav_days
            if day < today_hk
            and (nav_history[date_key(day)].get("closePriceHkd") or date_key(day) in hk_history)
        )
    )
    target_days = completed_days
    rows: list[dict[str, Any]] = []

    for day in target_days:
        key = date_key(day)
        fx_row = nearest_fx_at_or_before(fx["points"], day)
        stock_close, stock_used = carried_close(kr_history, day)
        nav_row = nav_history.get(key)
        if nav_row:
            nav_hkd = nav_row["navHkd"]
            history_row = hk_history.get(key)
            etf_price = nav_row.get("closePriceHkd") or (history_row["close"] if history_row else None)
            if etf_price is None:
                continue
            premium_pct = pct(etf_price / nav_hkd - 1)
            market_return_pct = None
            underlying_double_pct = None
            if rows:
                market_return_pct = pct(etf_price / rows[-1]["etfPrice"] - 1)
                underlying_double_pct = 2 * pct(
                    (stock_close * fx_row["rate"]) / (rows[-1]["stockPrice"] * rows[-1]["fx"]) - 1
                )
            row = {
                "date": key,
                "type": "official",
                "etfPrice": etf_price,
                "navHkd": nav_hkd,
                "stockPrice": stock_close,
                "stockDateUsed": stock_used,
                "fx": fx_row["rate"],
                "fxTimeHkt": fx_row["timeHkt"].strftime("%H:%M"),
                "fxMode": "fixed_hk_close",
                "premiumPct": premium_pct,
                "marketReturnPct": market_return_pct,
                "basePremiumPct": rows[-1]["premiumPct"] if rows else None,
                "marketReturnWithBasePremiumPct": (
                    market_return_pct + rows[-1]["premiumPct"] if rows and market_return_pct is not None else None
                ),
                "underlyingDoubleReturnPct": underlying_double_pct,
                "underlyingHkdReturnPct": underlying_double_pct / 2 if underlying_double_pct is not None else None,
                "source": nav_row["source"],
            }
        elif rows:
            row = estimate_row_from_previous(day, hk_history[key]["close"], stock_close, fx_row, rows[-1])
            row["source"] = "估算收盘"
        else:
            continue
        rows.append(row)

    current_key = date_key(today_hk)
    today_official = nav_history.get(current_key)
    if today_official and (current_key in hk_history or today_official.get("closePriceHkd")):
        stock_close, stock_used = carried_close(kr_history, today_hk)
        fx_row = nearest_fx_at_or_before(fx["points"], today_hk)
        etf_price = today_official.get("closePriceHkd") or hk_history[current_key]["close"]
        market_return_pct = pct(etf_price / rows[-1]["etfPrice"] - 1) if rows else None
        underlying_double_pct = (
            2 * pct((stock_close * fx_row["rate"]) / (rows[-1]["stockPrice"] * rows[-1]["fx"]) - 1)
            if rows
            else None
        )
        rows.append(
            {
                "date": current_key,
                "type": "official",
                "etfPrice": etf_price,
                "navHkd": today_official["navHkd"],
                "stockPrice": stock_close,
                "stockDateUsed": stock_used,
                "fx": fx_row["rate"],
                "fxTimeHkt": fx_row["timeHkt"].strftime("%H:%M"),
                "fxMode": "fixed_hk_close",
                "premiumPct": pct(etf_price / today_official["navHkd"] - 1),
                "marketReturnPct": market_return_pct,
                "basePremiumPct": rows[-1]["premiumPct"] if rows else None,
                "marketReturnWithBasePremiumPct": (
                    market_return_pct + rows[-1]["premiumPct"] if rows and market_return_pct is not None else None
                ),
                "underlyingDoubleReturnPct": underlying_double_pct,
                "underlyingHkdReturnPct": underlying_double_pct / 2 if underlying_double_pct is not None else None,
                "source": today_official["source"],
            }
        )
    elif rows:
        effective_base_row = roll_base_row_for_kr_only_days(rows[-1], kr_history, today_hk)
        live_row = estimate_row_from_previous(
            today_hk,
            hk_live["last"],
            kr_live["last"],
            realtime_fx,
            effective_base_row,
            stock_return_pct_override=kr_live.get("changePct"),
        )
        live_row.update(
            {
                "type": "live",
                "baseDate": effective_base_row["date"],
                "basePremiumSource": "kr_only_roll" if effective_base_row.get("rolledDays") else "previous_hk_close",
                "basePremiumOriginalDate": rows[-1]["date"],
                "basePremiumOriginalPct": rows[-1]["premiumPct"],
                "basePremiumRolledDays": effective_base_row.get("rolledDays", []),
                "source": "实时估算",
            }
        )
        rows.append(live_row)

    rows = rows[-7:]
    latest_row = rows[-1]

    return {
        "id": pair["id"],
        "name": pair["name"],
        "etf": {
            "code": pair["etfLabel"],
            "name": pair["etfName"],
            "quote": hk_live,
        },
        "stock": {
            "code": pair["stockLabel"],
            "name": pair["stockName"],
            "quote": kr_live,
        },
        "baseDate": latest_row.get("baseDate") or (rows[-2]["date"] if len(rows) > 1 else latest_row["date"]),
        "premiumPct": latest_row["premiumPct"],
        "navHkd": latest_row["navHkd"],
        "marketReturnPct": latest_row.get("marketReturnPct"),
        "basePremiumPct": latest_row.get("basePremiumPct"),
        "marketReturnWithBasePremiumPct": latest_row.get("marketReturnWithBasePremiumPct"),
        "underlyingHkdReturnPct": latest_row.get("underlyingHkdReturnPct"),
        "underlyingDoubleReturnPct": latest_row.get("underlyingDoubleReturnPct"),
        "premiumSource": latest_row["source"],
        "fxUsedForUnderlying": {
            "rate": realtime_fx["rate"],
            "mode": realtime_fx["mode"],
            "timeHkt": realtime_fx["timeHkt"].isoformat(timespec="seconds"),
        },
        "rows": rows,
    }


def compute_hynix_adr(
    hynix_pair: dict[str, Any],
    krwhkd_fx: dict[str, Any],
    usdhkd_fx: dict[str, Any],
) -> dict[str, Any]:
    quote = fetch_hynix_adr_quote()
    stock_quote = hynix_pair["stock"]["quote"]
    stock_price_krw = float(stock_quote["last"])
    krwhkd_rate = float(krwhkd_fx["latest"]["rate"])
    usdhkd_rate = float(usdhkd_fx["latest"]["rate"])
    fair_price_usd = stock_price_krw * krwhkd_rate / usdhkd_rate / HYNIX_ADR_RATIO
    if fair_price_usd <= 0:
        raise RuntimeError("Invalid theoretical ADR price")
    return {
        "name": "SK海力士 ADR",
        "ticker": quote["ticker"],
        "symbol": quote["symbol"],
        "ratio": HYNIX_ADR_RATIO,
        "ratioText": "10 ADR = 1股韩国普通股",
        "adrPriceUsd": quote["last"],
        "fairPriceUsd": fair_price_usd,
        "premiumPct": pct(quote["last"] / fair_price_usd - 1),
        "stockPriceKrw": stock_price_krw,
        "stockTimeKst": stock_quote.get("timeKst"),
        "krwhkd": krwhkd_rate,
        "usdhkd": usdhkd_rate,
        "krwPerUsd": usdhkd_rate / krwhkd_rate,
        "adrSession": quote.get("session"),
        "adrTimeHkt": quote["timeHkt"].isoformat(timespec="seconds"),
        "fxTimeHkt": min(
            krwhkd_fx["latest"]["timeHkt"],
            usdhkd_fx["latest"]["timeHkt"],
        ).isoformat(timespec="seconds"),
        "exchange": quote["exchange"],
        "source": f'{quote["source"]} / Naver / FX_IDC',
    }


def build_snapshot() -> dict[str, Any]:
    now_hk = datetime.now(HK_TZ)
    fx = fetch_fx_series()
    usdhkd_fx = fetch_usdhkd_series(refresh_live=True)
    live_fx = realtime_fx_snapshot(fx)
    pairs = [compute_pair(pair, fx, usdhkd_fx, now_hk.date(), live_fx) for pair in PAIRS]
    try:
        hynix_pair = next(pair for pair in pairs if pair["id"] == "hynix")
        hynix_adr = compute_hynix_adr(hynix_pair, fx, usdhkd_fx)
    except Exception as exc:
        hynix_adr = {"error": str(exc)}
    return {
        "generatedAt": now_hk.isoformat(timespec="seconds"),
        "startDate": pairs[0]["rows"][0]["date"] if pairs and pairs[0]["rows"] else date_key(START_DATE),
        "formula": "Official premium = ETF close / official NAV - 1; Live estimated premium = ETF price / estimated NAV - 1, where estimated NAV compounds daily 2x stock returns from the last official NAV",
        "fx": {
            "symbol": "KRWHKD",
            "source": fx["source"],
            "description": fx["description"],
            "rate": live_fx["rate"],
            "mode": live_fx["mode"],
            "timeUtc": live_fx["timeUtc"].isoformat(timespec="seconds"),
            "timeHkt": live_fx["timeHkt"].isoformat(timespec="seconds"),
        },
        "hynixAdr": hynix_adr,
        "pairs": pairs,
    }


def refresh_snapshot_cache() -> None:
    global _CACHE_REFRESHING
    try:
        data = build_snapshot()
        with _CACHE_LOCK:
            _CACHE.update({"at": time.time(), "data": data, "warning": None})
    except Exception as exc:
        with _CACHE_LOCK:
            _CACHE["warning"] = str(exc)
    finally:
        with _CACHE_LOCK:
            _CACHE_REFRESHING = False


class Handler(SimpleHTTPRequestHandler):
    def translate_path(self, path: str) -> str:
        parsed = urlparse(path)
        if parsed.path == "/":
            return str(STATIC_DIR / "index.html")
        return str(STATIC_DIR / parsed.path.lstrip("/"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/snapshot":
            self.handle_snapshot()
            return
        super().do_GET()

    def handle_snapshot(self) -> None:
        global _CACHE_REFRESHING
        ttl = 1.0
        now = time.time()
        status = 200
        try:
            with _CACHE_LOCK:
                cached_data = _CACHE["data"]
                cached_at = _CACHE["at"]
                warning = _CACHE.get("warning")
                should_refresh = cached_data is not None and now - cached_at > ttl and not _CACHE_REFRESHING
                if should_refresh:
                    _CACHE_REFRESHING = True

            if cached_data is None:
                cached_data = build_snapshot()
                with _CACHE_LOCK:
                    _CACHE.update({"at": time.time(), "data": cached_data, "warning": None})
            elif should_refresh:
                threading.Thread(target=refresh_snapshot_cache, daemon=True).start()

            result = dict(cached_data)
            if warning:
                result["stale"] = True
                result["warning"] = warning
        except Exception as exc:
            with _CACHE_LOCK:
                fallback = _CACHE["data"]
            if fallback is not None:
                result = dict(fallback)
                result["stale"] = True
                result["warning"] = str(exc)
            else:
                status = 500
                result = {"error": str(exc)}
        payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"ETF realtime dashboard: http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
