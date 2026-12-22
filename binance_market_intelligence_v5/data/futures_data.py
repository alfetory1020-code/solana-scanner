import requests

TIMEOUT = 10


def _get_json(url: str, params: dict | None = None) -> dict | list | None:
    try:
        resp = requests.get(url, params=params, timeout=TIMEOUT)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return None


def get_funding_rate(symbol: str) -> tuple[float | None, str | None]:
    """يجلب Funding Rate لكل منصة بشكل مستقل."""
    # 1. Binance USD-M
    data = _get_json(
        "https://fapi.binance.com/fapi/v1/premiumIndex",
        params={"symbol": symbol},
    )
    if isinstance(data, dict) and data.get("lastFundingRate") is not None:
        return float(data["lastFundingRate"]), "binance"

    # 2. Bybit Linear
    data = _get_json(
        "https://api.bybit.com/v5/market/tickers",
        params={"category": "linear", "symbol": symbol},
    )
    if isinstance(data, dict):
        items = data.get("result", {}).get("list", [])
        if items and items[0].get("fundingRate") is not None:
            return float(items[0]["fundingRate"]), "bybit"

    # 3. OKX Swap (تحويل BTCUSDT -> BTC-USDT-SWAP)
    if symbol.endswith("USDT"):
        base = symbol[:-4]
        inst_id = f"{base}-USDT-SWAP"
        data = _get_json(
            "https://www.okx.com/api/v5/public/funding-rate",
            params={"instId": inst_id},
        )
        if isinstance(data, dict):
            items = data.get("data", [])
            if items and items[0].get("fundingRate") is not None:
                return float(items[0]["fundingRate"]), "okx"

    return None, None


def get_open_interest(symbol: str) -> tuple[float | None, str | None]:
    """يجلب Open Interest بشكل مستقل عن Funding Rate."""
    # 1. Binance USD-M
    data = _get_json(
        "https://fapi.binance.com/fapi/v1/openInterest",
        params={"symbol": symbol},
    )
    if isinstance(data, dict) and data.get("openInterest") is not None:
        return float(data["openInterest"]), "binance"

    # 2. Bybit Linear
    data = _get_json(
        "https://api.bybit.com/v5/market/open-interest",
        params={"category": "linear", "symbol": symbol, "intervalTime": "1h", "limit": 1},
    )
    if isinstance(data, dict):
        items = data.get("result", {}).get("list", [])
        if items and items[0].get("openInterest") is not None:
            return float(items[0]["openInterest"]), "bybit"

    # 3. OKX Swap
    if symbol.endswith("USDT"):
        base = symbol[:-4]
        inst_id = f"{base}-USDT-SWAP"
        data = _get_json(
            "https://www.okx.com/api/v5/public/open-interest",
            params={"instId": inst_id},
        )
        if isinstance(data, dict):
            items = data.get("data", [])
            if items and items[0].get("oi") is not None:
                return float(items[0]["oi"]), "okx"

    return None, None


def get_futures_metrics(symbol: str) -> dict:
    """يجمع مؤشرات Futures مع تتبع مصدر كل حقل على حدة."""
    funding, funding_src = get_funding_rate(symbol)
    oi, oi_src = get_open_interest(symbol)

    mark_price = None
    mark_src = None
    data = _get_json(
        "https://fapi.binance.com/fapi/v1/premiumIndex",
        params={"symbol": symbol},
    )
    if isinstance(data, dict) and data.get("markPrice") is not None:
        mark_price = float(data["markPrice"])
        mark_src = "binance"

    return {
        "symbol": symbol,
        "funding_rate": funding,
        "funding_source": funding_src,
        "open_interest": oi,
        "oi_source": oi_src,
        "mark_price": mark_price,
        "mark_source": mark_src,
    }
