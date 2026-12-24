import requests
from data.data_validation import drop_unclosed_candle

TIMEOUT = 15
BASE_URLS = (
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
)
HEADERS = {"User-Agent": "Mozilla/5.0"}


def _get_json(path: str, params: dict | None = None) -> dict | list | None:
    error = "unknown"
    for base_url in BASE_URLS:
        try:
            resp = requests.get(f"{base_url}{path}", params=params, headers=HEADERS, timeout=TIMEOUT)
            # طلب خاطئ (رمز غير موجود) أو تجاوز الحد: لا فائدة من تجربة بقية الروابط
            if resp.status_code in (400, 418, 429):
                print(f"Binance {resp.status_code}: {path} {params}")
                return None
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            error = type(exc).__name__
    print(f"Binance request failed ({error}): {path} {params}")
    return None


def _is_leveraged(symbol: str, all_symbols: set[str]) -> bool:
    """BTCUPUSDT رمز رافعة لأن BTCUSDT موجود، أما JUPUSDT فعملة عادية."""
    base = symbol.removesuffix("USDT")
    return any(
        base.endswith(s) and f"{base.removesuffix(s)}USDT" in all_symbols
        for s in ("UP", "DOWN", "BULL", "BEAR")
    )


def get_top_usdt_pairs(limit: int = 50) -> list[str]:
    """يجلب أعلى أزواج USDT سيولة في Spot من Binance."""
    data = _get_json("/api/v3/ticker/24hr")
    if not isinstance(data, list):
        return []

    stable_bases = ("USDCUSDT", "FDUSDUSDT", "DAIUSDT", "TUSDUSDT", "USDPUSDT", "EURUSDT")
    all_symbols = {item.get("symbol", "") for item in data}

    pairs = []
    for item in data:
        symbol = item.get("symbol", "")
        if not symbol.endswith("USDT") or symbol in stable_bases or _is_leveraged(symbol, all_symbols):
            continue
        try:
            quote_vol = float(item.get("quoteVolume", 0))
        except (TypeError, ValueError):
            continue
        pairs.append((symbol, quote_vol))

    pairs.sort(key=lambda x: x[1], reverse=True)
    return [symbol for symbol, _ in pairs[:limit]]


def get_closed_klines(symbol: str, interval: str = "1h", limit: int = 250) -> list[dict]:
    """يجلب الشموع المغلقة فقط ويحولها إلى قائمة قواميس نظيفة."""
    raw = _get_json("/api/v3/klines", params={"symbol": symbol, "interval": interval, "limit": limit})
    if not isinstance(raw, list):
        return []

    candles = []
    for row in drop_unclosed_candle(raw, close_time_index=6):
        if len(row) < 7:
            continue
        candles.append(
            {
                "open_time": int(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
                "close_time": int(row[6]),
            }
        )
    return candles
