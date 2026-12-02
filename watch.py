#!/usr/bin/env python3
"""Market news watcher: RSS -> score -> Telegram. Python 3.9, stdlib only.

Scoring: keywords by default; if ANTHROPIC_API_KEY is set, an LLM rates each
candidate 1-10 and writes a one-line Ukrainian summary.
Usage: python3 watch.py [--dry-run] [--digest]
"""
import json, os, re, sys, hashlib, time, html
import urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
try:
    import extras
except Exception as _e:  # keep core watcher alive if extras is missing/broken
    extras = None
    print(f"[warn] extras unavailable: {_e}", file=sys.stderr)
STATE = BASE / "state.json"
DRY = "--dry-run" in sys.argv
DIGEST = "--digest" in sys.argv


def load_env():
    p = BASE / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def http(url, data=None, headers=None, timeout=20):
    h = {"User-Agent": "Mozilla/5.0 (market-watch)"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(t):
    t = html.unescape(re.sub(r"<[^>]+>", " ", t or ""))
    return re.sub(r"\s+", " ", t).strip()


def fetch(feed):
    items = []
    try:
        root = ET.fromstring(http(feed["url"]))
    except Exception as e:
        print(f"[warn] {feed['name']}: {e}", file=sys.stderr)
        return items
    for it in list(root.iter("item")) + list(root.iter("{http://www.w3.org/2005/Atom}entry")):
        def g(tag):
            el = it.find(tag)
            if el is None:
                el = it.find("{http://www.w3.org/2005/Atom}" + tag)
            return el
        title = g("title"); link = g("link"); desc = g("description") or g("summary")
        url = (link.text or link.attrib.get("href", "")) if link is not None else ""
        t = clean(title.text if title is not None else "")
        if not t:
            continue
        items.append({
            "source": feed["name"], "weight": feed.get("weight", 1),
            "title": t, "summary": clean(desc.text if desc is not None else "")[:400],
            "url": url.strip(),
            "id": hashlib.sha1((url or t).encode()).hexdigest(),
        })
    return items


def kw_score(item, cfg):
    text = (item["title"] + " " + item["summary"]).lower()
    def hits(words):
        return [m.group(0) for k in words for m in [re.search(r"\b(?:" + k + r")\b", text)] if m]
    hi, mid = hits(cfg["keywords"]["high"]), hits(cfg["keywords"]["mid"])
    if not hi and not mid:
        return 0, ""
    bonus = cfg.get("trusted_bonus", 3) if item["weight"] >= 3 else 0
    score = bonus + 4 * len(hi[:2]) + 1.5 * len(mid[:3])
    return min(10, round(score)), ", ".join(hi[:2] + mid[:2])


def llm_score(items, key):
    prompt = (
        "Ти аналітик ринків (крипта та акції США). Для кожної новини дай оцінку "
        "впливу на ринок 1-10 (10 = різкий рух BTC/індексів) і одне речення українською, чому це важливо. "
        'Відповідай ТІЛЬКИ JSON-масивом: [{"i":0,"score":7,"why":"..."}].\n\n'
        + "\n".join(f"{i}. [{x['source']}] {x['title']} — {x['summary'][:200]}" for i, x in enumerate(items))
    )
    body = json.dumps({"model": os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5"), "max_tokens": 2000,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    out = json.loads(http("https://api.anthropic.com/v1/messages", body, {
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}, 60))
    txt = out["content"][0]["text"]
    return {r["i"]: r for r in json.loads(txt[txt.index("["): txt.rindex("]") + 1])}


def telegram(text, url=None, title=None):
    """Send to all chats. If url/title given, add Google Translate (Ukrainian) buttons."""
    tok = os.environ.get("TELEGRAM_BOT_TOKEN")
    chats = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
    if DRY or not tok or not chats:
        print("---- (not sent) ----\n" + text[:500] + ("\n[кнопки: переклад]" if (url or title) else "") + "\n")
        return
    row = []
    if url and url.startswith("http"):
        row.append({"text": "🌐 Стаття українською", "url": "https://translate.google.com/translate?sl=auto&tl=uk&u=" + urllib.parse.quote(url, safe="")})
    if title:
        row.append({"text": "🔤 Переклад тексту", "url": "https://translate.google.com/?sl=auto&tl=uk&op=translate&text=" + urllib.parse.quote(title[:1500])})
    for chat in chats:
        payload = {"chat_id": chat, "text": text, "disable_web_page_preview": "true"}
        if row:
            payload["reply_markup"] = json.dumps({"inline_keyboard": [row]})
        try:
            http(f"https://api.telegram.org/bot{tok}/sendMessage", urllib.parse.urlencode(payload).encode())
        except Exception as e:
            print(f"[warn] telegram {chat}: {e}", file=sys.stderr)


def check_prices(cfg, state):
    pc = cfg.get("prices")
    if not pc:
        return
    try:
        data = json.loads(http("https://api.coingecko.com/api/v3/simple/price?ids=" + ",".join(pc["coins"]) + "&vs_currencies=usd"))
    except Exception as e:
        print(f"[warn] prices: {e}", file=sys.stderr); return
    now = time.time(); hist = state.setdefault("prices", {}); cool = state.setdefault("price_alert", {})
    for cid, sym in pc["coins"].items():
        p = data.get(cid, {}).get("usd")
        if not p:
            continue
        h = [x for x in hist.get(cid, []) if now - x[0] < pc["window_min"] * 60 * 1.5] + [[now, p]]
        hist[cid] = h
        old = next((x for x in h if now - x[0] >= pc["window_min"] * 60 * 0.6), None)
        if old and now - cool.get(cid, 0) > pc["cooldown_min"] * 60:
            ch = (p / old[1] - 1) * 100
            if abs(ch) >= pc["move_pct"]:
                cool[cid] = now
                mins = round((now - old[0]) / 60)
                telegram(f"{'🟢📈' if ch > 0 else '🔴📉'} {sym} {ch:+.1f}% за ~{mins} хв\nЦіна: ${p:,.0f} (було ${old[1]:,.0f})")


def check_polymarket(cfg, state):
    pm = cfg.get("polymarket")
    if not pm:
        return
    try:
        mk = json.loads(http("https://gamma-api.polymarket.com/markets?active=true&closed=false&order=volume24hr&ascending=false&limit=100"))
    except Exception as e:
        print(f"[warn] polymarket: {e}", file=sys.stderr); return
    now = time.time(); base = state.setdefault("poly", {})
    for m in mk:
        try:
            q = m["question"]; vol = float(m.get("volume24hr") or 0)
            if vol < pm["min_volume24h"] or not any(re.search(r"\b" + t, q.lower()) for t in pm["topics"]):
                continue
            p = float(json.loads(m["outcomePrices"])[0]) * 100
        except Exception:
            continue
        b = base.get(str(m["id"]))
        if b is None or now - b[0] > 6 * 3600:
            base[str(m["id"])] = [now, p]; continue
        if abs(p - b[1]) >= pm["move_pts"]:
            telegram(f"🎲 Polymarket: {q}\nЙмовірність 'Yes': {b[1]:.0f}% → {p:.0f}% (обсяг 24г ${vol:,.0f})\nhttps://polymarket.com/event/{m.get('events', [{}])[0].get('slug', m.get('slug', ''))}")
            base[str(m["id"])] = [now, p]
    state["poly"] = {k: v for k, v in base.items() if now - v[0] < 24 * 3600}


def send_top():
    """Top-10 gainers and losers over 24h among liquid coins (CoinGecko, no key)."""
    cfg = json.loads((BASE / "sources.json").read_text()).get("top", {})
    min_cap, min_vol = cfg.get("min_market_cap", 100_000_000), cfg.get("min_volume_24h", 10_000_000)
    try:
        data = json.loads(http("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc"
                               "&per_page=250&page=1&price_change_percentage=24h", timeout=30))
    except Exception as e:
        print(f"[warn] top: {e}", file=sys.stderr); return
    coins = [c for c in data if c.get("price_change_percentage_24h") is not None
             and c["symbol"].lower() not in cfg.get("exclude", [])
             and "tokenized" not in c["name"].lower() and "bstock" not in c["id"].lower()
             and (c.get("market_cap") or 0) >= min_cap and (c.get("total_volume") or 0) >= min_vol]
    coins.sort(key=lambda c: c["price_change_percentage_24h"])

    def fmt(c):
        p = c["current_price"]
        ps = f"${p:,.2f}" if p >= 1 else f"${p:.4g}"
        return f"{c['symbol'].upper():<8} {c['price_change_percentage_24h']:+6.1f}%  {ps}"

    gain, lose = coins[::-1][:10], coins[:10]
    text = ("📊 ТОП-10 КРИПТОВАЛЮТ ЗА ПОПЕРЕДНІ 24 ГОДИНИ\n\n🟢 Зростання\n" + "\n".join(fmt(c) for c in gain)
            + "\n\n🔴 Падіння\n" + "\n".join(fmt(c) for c in lose)
            + f"\n\nСеред {len(coins)} монет з капіталізацією від ${min_cap/1e6:.0f} млн і обсягом від ${min_vol/1e6:.0f} млн за добу. Дрібні монети виключено, щоб уникнути шуму.")
    telegram(text)


def main():
    load_env()
    if "--top" in sys.argv:
        send_top(); return
    if "--brief" in sys.argv:
        if extras: extras.morning_brief(telegram)
        return
    cfg = json.loads((BASE / "sources.json").read_text())
    state = json.loads(STATE.read_text()) if STATE.exists() else {"seen": {}, "pending": []}
    first_run = not STATE.exists()
    seen = state["seen"]

    fresh = []
    for f in cfg["feeds"]:
        for it in fetch(f):
            if it["id"] not in seen:
                seen[it["id"]] = int(time.time())
                fresh.append(it)
    if first_run and not DRY:
        print(f"first run: marked {len(fresh)} existing items as seen, no alerts")
        fresh = []

    cands = []
    for it in fresh:
        s, why = kw_score(it, cfg)
        if s >= 4:
            it["score"], it["why"] = s, why
            cands.append(it)
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key and cands:
        try:
            r = llm_score(cands[:30], key)
            for i, it in enumerate(cands[:30]):
                if i in r:
                    it["score"], it["why"] = r[i]["score"], r[i]["why"]
        except Exception as e:
            print(f"[warn] LLM scoring failed, using keywords: {e}", file=sys.stderr)

    thr = cfg["alert_threshold"]
    for it in sorted(cands, key=lambda x: -x["score"]):
        if it["score"] >= thr:
            telegram(f"🔔 {it['score']}/10 · {it['source']}\n{it['title'][:300]}\n{it['why']}\n{it['url']}", url=it["url"], title=it["title"])
        elif it["score"] >= 5:
            state["pending"].append({k: it[k] for k in ("source", "title", "url", "score")})

    if DIGEST and state["pending"]:
        top = sorted(state["pending"], key=lambda x: -x["score"])[:10]
        telegram("📰 Дайджест\n\n" + "\n\n".join(f"• {x['title']} ({x['source']})\n{x['url']}" for x in top))
        state["pending"] = []

    check_prices(cfg, state)
    check_polymarket(cfg, state)
    if extras:
        extras.run_checks(telegram, state)

    cutoff = time.time() - 7 * 86400
    state["seen"] = {k: v for k, v in seen.items() if v > cutoff}
    state["pending"] = state["pending"][-100:]
    if not DRY:
        STATE.write_text(json.dumps(state))
    print(f"fetched new: {len(fresh)}, candidates: {len(cands)}")


if __name__ == "__main__":
    main()
