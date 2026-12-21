import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
IS_MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

MIN_LIQUIDITY_USD = 50_000
MIN_VOLUME_H24_USD = 100_000
MIN_MARKET_CAP_USD = 150_000
MAX_MARKET_CAP_USD = 50_000_000
MIN_PAIR_AGE_HOURS = 24
MIN_TXNS_H1 = 40
MIN_BUY_RATIO_H1 = 1.05
MAX_PRICE_CHANGE_H1_PCT = 120.0
MIN_LIQ_TO_MC_RATIO = 0.05

SOURCES = [
    "https://api.dexscreener.com/token-profiles/latest/v1",
    "https://api.dexscreener.com/token-boosts/latest/v1",
    "https://api.dexscreener.com/token-boosts/top/v1",
]

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "SolanaScanner/1.0"})


def send_telegram(text: str) -> None:
    if not TOKEN or not CHAT_ID:
        print("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
        return
    resp = SESSION.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    resp.raise_for_status()


def to_float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def main():
    addresses = set()
    for url in SOURCES:
        try:
            r = SESSION.get(url, timeout=15)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("chainId") == "solana":
                        addr = (item.get("tokenAddress") or "").strip()
                        if addr:
                            addresses.add(addr)
        except Exception as e:
            print("Source error:", url, e)

    addrs = sorted(addresses)
    pairs = []
    for i in range(0, len(addrs), 30):
        chunk = addrs[i : i + 30]
        try:
            r = SESSION.get(
                f"https://api.dexscreener.com/tokens/v1/solana/{','.join(chunk)}",
                timeout=15,
            )
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                pairs.extend(p for p in data if isinstance(p, dict))
        except Exception as e:
            print("Tokens error:", e)
        time.sleep(0.4)

    found = []
    seen = set()
    for p in pairs:
        if p.get("chainId") != "solana":
            continue
        base = p.get("baseToken") or {}
        addr = str(base.get("address") or "").strip()
        if not addr or addr in seen:
            continue

        liq = to_float((p.get("liquidity") or {}).get("usd"))
        mc = to_float(p.get("marketCap") or p.get("fdv"))
        vol24 = to_float((p.get("volume") or {}).get("h24"))
        vol1 = to_float((p.get("volume") or {}).get("h1"))
        chg1 = to_float((p.get("priceChange") or {}).get("h1"))
        chg24 = to_float((p.get("priceChange") or {}).get("h24"))
        tx1 = (p.get("txns") or {}).get("h1") or {}
        buys = int(to_float(tx1.get("buys")))
        sells = int(to_float(tx1.get("sells")))
        ratio = (buys / sells) if sells > 0 else float(buys)
        created = p.get("pairCreatedAt")
        if not created:
            continue
        age_h = (time.time() * 1000 - float(created)) / (1000 * 3600)

        if (
            liq < MIN_LIQUIDITY_USD
            or vol24 < MIN_VOLUME_H24_USD
            or mc < MIN_MARKET_CAP_USD
            or mc > MAX_MARKET_CAP_USD
            or age_h < MIN_PAIR_AGE_HOURS
            or (buys + sells) < MIN_TXNS_H1
            or ratio < MIN_BUY_RATIO_H1
            or chg1 > MAX_PRICE_CHANGE_H1_PCT
            or (mc > 0 and liq / mc < MIN_LIQ_TO_MC_RATIO)
        ):
            continue

        seen.add(addr)
        found.append({
            "name": str(base.get("name") or "Unknown"),
            "symbol": str(base.get("symbol") or "???"),
            "addr": addr,
            "dex": str(p.get("dexId") or "unknown"),
            "price": str(p.get("priceUsd") or "0"),
            "liq": liq,
            "mc": mc,
            "vol24": vol24,
            "vol1": vol1,
            "chg1": chg1,
            "chg24": chg24,
            "buys": buys,
            "sells": sells,
            "ratio": ratio,
            "age_d": age_h / 24,
            "url": str(p.get("url") or f"https://dexscreener.com/solana/{addr}"),
        })

    for info in found[:10]:
        liq_pct = (info["liq"] / info["mc"] * 100) if info["mc"] > 0 else 0
        msg = (
            f"🔎 <b>تنبيه مراقبة — Solana</b>\n"
            f"العملة: <b>{info['name']} (${info['symbol']})</b> | <code>{info['dex']}</code>\n"
            f"💵 السعر: <code>${info['price']}</code>\n"
            f"💧 السيولة: <b>${info['liq']:,.0f}</b> ({liq_pct:.1f}% من السوقية)\n"
            f"📊 القيمة السوقية: <b>${info['mc']:,.0f}</b>\n"
            f"🔄 الحجم (24س): <b>${info['vol24']:,.0f}</b> | (1س): <b>${info['vol1']:,.0f}</b>\n"
            f"📈 التغير: ساعة <b>{info['chg1']:+.1f}%</b> | يوم <b>{info['chg24']:+.1f}%</b>\n"
            f"🛒 صفقات آخر ساعة: شراء <b>{info['buys']}</b> / بيع <b>{info['sells']}</b> ({info['ratio']:.2f}x)\n"
            f"📅 عمر الزوج: <b>{info['age_d']:.1f} يوم</b>\n"
            f"📋 العقد:\n<code>{info['addr']}</code>\n"
            f"🔗 <a href=\"{info['url']}\">فتح على DexScreener</a>\n"
            f"⚠️ <i>فرز آلي فقط وليس توصية شراء.</i>"
        )
        send_telegram(msg)
        time.sleep(1)

    if IS_MANUAL:
        send_telegram(
            f"✅ <b>البوت متصل ويعمل بنجاح!</b>\n"
            f"تم فحص <b>{len(addrs)}</b> عملة على Solana، ووجدنا <b>{len(found)}</b> عملة تطابق الفلاتر الآن."
        )


if __name__ == "__main__":
    main()
