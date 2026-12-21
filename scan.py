import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
IS_MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

# فلاتر DexScreener (السوق والسيولة)
MIN_LIQUIDITY_USD = 50_000
MIN_VOLUME_H24_USD = 100_000
MIN_MARKET_CAP_USD = 150_000
MAX_MARKET_CAP_USD = 50_000_000
MIN_PAIR_AGE_HOURS = 24
MIN_TXNS_H1 = 40
MIN_BUY_RATIO_H1 = 1.05
MAX_PRICE_CHANGE_H1_PCT = 120.0
MIN_LIQ_TO_MC_RATIO = 0.05

# فلاتر RugCheck (أمان العقد)
MAX_RUGCHECK_SCORE = 35   # كلما كان أقل كان أنظف (من 0 إلى 100)
BLOCK_ON_DANGER = True    # استبعاد أي عملة فيها تحذير خطر (danger)

SOURCES = [
    "https://api.dexscreener.com/token-profiles/latest/v1",
    "https://api.dexscreener.com/token-boosts/latest/v1",
    "https://api.dexscreener.com/token-boosts/top/v1",
]

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "SolanaScanner/2.0"})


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


def check_rugcheck(mint: str):
    """فحص العقد عبر RugCheck API المجانية (للقراءة فقط)."""
    url = f"https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary"
    try:
        r = SESSION.get(url, timeout=15)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            return False, None
    except Exception as e:
        print("RugCheck error:", mint, e)
        return False, None

    risks = data.get("risks") or []
    score_norm = data.get("score_normalised")
    score_raw = data.get("score")
    score = to_float(score_norm if score_norm is not None else score_raw, 999.0)

    has_danger = False
    warnings = []
    for item in risks:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        level = str(item.get("level") or "").strip().lower()
        if level == "danger":
            has_danger = True
        if name and level in ("danger", "warn"):
            warnings.append(f"{name} ({level})")

    if BLOCK_ON_DANGER and has_danger:
        return False, {"score": score, "warnings": warnings, "blocked": True}
    if score_norm is not None and score > MAX_RUGCHECK_SCORE:
        return False, {"score": score, "warnings": warnings, "blocked": True}

    lp_locked = data.get("lpLockedPct")
    lp_text = f"{to_float(lp_locked):.1f}%" if lp_locked is not None else "راجع التقرير"

    return True, {
        "score": score,
        "warnings": warnings[:3],
        "lp_locked": lp_text,
        "is_norm": score_norm is not None,
    }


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

    candidates = []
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
        candidates.append({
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

    passed = []
    rejected_rug = 0
    for info in candidates:
        ok, rug = check_rugcheck(info["addr"])
        time.sleep(0.5)
        if not ok:
            rejected_rug += 1
            continue
        info["rug"] = rug
        passed.append(info)

    for info in passed[:10]:
        liq_pct = (info["liq"] / info["mc"] * 100) if info["mc"] > 0 else 0
        rug = info["rug"]
        score_label = f"{rug['score']:.0f}/100" if rug["is_norm"] else f"{rug['score']:.0f}"
        warn_text = "، ".join(rug["warnings"]) if rug["warnings"] else "لا توجد تحذيرات خطيرة"
        rug_url = f"https://rugcheck.xyz/tokens/{info['addr']}"

        msg = (
            f"🛡️ <b>تنبيه مراقبة + فحص أمان — Solana</b>\n"
            f"العملة: <b>{info['name']} (${info['symbol']})</b> | <code>{info['dex']}</code>\n"
            f"💵 السعر: <code>${info['price']}</code>\n"
            f"💧 السيولة: <b>${info['liq']:,.0f}</b> ({liq_pct:.1f}% من السوقية)\n"
            f"📊 القيمة السوقية: <b>${info['mc']:,.0f}</b>\n"
            f"🔄 الحجم (24س): <b>${info['vol24']:,.0f}</b> | (1س): <b>${info['vol1']:,.0f}</b>\n"
            f"📈 التغير: ساعة <b>{info['chg1']:+.1f}%</b> | يوم <b>{info['chg24']:+.1f}%</b>\n"
            f"🛒 صفقات آخر ساعة: شراء <b>{info['buys']}</b> / بيع <b>{info['sells']}</b> ({info['ratio']:.2f}x)\n"
            f"📅 عمر الزوج: <b>{info['age_d']:.1f} يوم</b>\n\n"
            f"🔐 <b>فحص RugCheck:</b>\n"
            f"• درجة المخاطرة: <b>{score_label}</b>\n"
            f"• السيولة المقفلة: <b>{rug['lp_locked']}</b>\n"
            f"• الملاحظات: {warn_text}\n\n"
            f"📋 العقد:\n<code>{info['addr']}</code>\n"
            f"🔗 <a href=\"{info['url']}\">DexScreener</a> | <a href=\"{rug_url}\">تقرير RugCheck</a>\n"
            f"⚠️ <i>فرز آلي فقط وليس توصية شراء.</i>"
        )
        send_telegram(msg)
        time.sleep(1)

    if IS_MANUAL:
        send_telegram(
            f"✅ <b>النسخة المطوّرة (مع فحص RugCheck) تعمل بنجاح!</b>\n"
            f"• عملات Solana المفحوصة: <b>{len(addrs)}</b>\n"
            f"• اجتازت DexScreener: <b>{len(candidates)}</b>\n"
            f"• استُبعدت بسبب مخاطر العقد/الفحص: <b>{rejected_rug}</b>\n"
            f"• تنبيهات مرسلة: <b>{len(passed)}</b>"
        )


if __name__ == "__main__":
    main()
