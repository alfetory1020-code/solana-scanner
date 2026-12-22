import requests
from data.data_validation import drop_enclosed_candle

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
    for base_url in BASE_URLS:
        try:
            resp = requests.get(
                f"{base_url}{path}",
                params=params,
                headers=HEADERS,
                timeout=TIMEOUT,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception:
            continue
    return None


def get_top_usdt_pairs(limit: int = 50) -> list[str]:
    """يجلب أعلى أزواج USDT سيولة في Spot من Binance."""
    data = _get_json("/api/v3/ticker/24hr")
    if not isinstance(data, list):
        return []

    excluded_suffixes = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
    stable_bases = ("USDCUSDT", "FDUSDUSDT", "DAIUSDT", "TUSDUSDT", "USDPUSDT", "EURUSDT")

    pairs = []
    for item in data:
        symbol = item.get("symbol", "")
        if not symbol.endswith("USDT") or symbol in stable_bases or symbol.endswith(excluded_suffixes):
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

    closed = drop_enclosed_candle(raw, close_time_index=6)
    candles = []
    for row in closed:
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
