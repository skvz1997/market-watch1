"""Additional monitors for watch.py. Python 3.9, stdlib only, all free public APIs.

Every function takes `tg` (send-to-Telegram callable) and, where needed, the shared `state` dict.
Each source is wrapped in safe(): a failing/geo-blocked source is logged and skipped, never fatal.
"""
import json, sys, time, urllib.request
from datetime import datetime, timezone, timedelta

try:
    from zoneinfo import ZoneInfo
    KYIV = ZoneInfo("Europe/Kyiv")
except Exception:  # no tz database
    KYIV = timezone(timedelta(hours=2))

UA = "Mozilla/5.0 (compatible; market-watch)"


def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def safe(name, fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        print(f"[warn] {name}: {type(e).__name__}: {e}", file=sys.stderr)
        return None


def money(x):
    x = float(x)
    for unit, d in (("млрд", 1e9), ("млн", 1e6), ("тис.", 1e3)):
        if abs(x) >= d:
            return f"${x / d:,.1f} {unit}"
    return f"${x:,.0f}"


def pct(x):
    return f"{x:+.1f}%"


# ───────────────────────── Ранкова зведена інформація ─────────────────────────

def crypto_mood():
    lines = []
    fg = get("https://api.alternative.me/fng/?limit=2")["data"]
    now, prev = fg[0], fg[1] if len(fg) > 1 else None
    s = f"😨 Fear & Greed: {now['value']}/100 ({now['value_classification']})"
    if prev:
        s += f", вчора {prev['value']}"
    lines.append(s)

    g = get("https://api.coingecko.com/api/v3/global")["data"]
    lines.append(f"₿ Домінація BTC: {g['market_cap_percentage']['btc']:.1f}%")
    lines.append(f"🌐 Капіталізація крипторинку: {money(g['total_market_cap']['usd'])} ({pct(g['market_cap_change_percentage_24h_usd'])} за 24г)")
    return lines


def stablecoins_line():
    assets = get("https://stablecoins.llama.fi/stablecoins?includePrices=false")["peggedAssets"]
    now = prev = 0.0
    for a in assets:
        if a.get("pegType") != "peggedUSD":
            continue
        now += (a.get("circulating") or {}).get("peggedUSD") or 0
        prev += (a.get("circulatingPrevDay") or {}).get("peggedUSD") or 0
    if not prev:
        return None
    diff = now - prev
    arrow = "приплив" if diff > 0 else "відплив"
    return f"💵 Стейблкоїни (USD): {money(now)}, {arrow} {money(abs(diff))} за добу ({pct((now / prev - 1) * 100)})"


def tvl_line():
    ch = get("https://api.llama.fi/charts")
    if len(ch) < 2:
        return None
    a, b = ch[-1]["totalLiquidityUSD"], ch[-2]["totalLiquidityUSD"]
    return f"🏦 DeFi TVL: {money(a)} ({pct((a / b - 1) * 100)} за добу)"


MACRO = [("S&P 500", "^GSPC", "idx"), ("Nasdaq", "^IXIC", "idx"), ("VIX (страх)", "^VIX", "idx"),
         ("Долар DXY", "DX-Y.NYB", "idx"), ("Золото", "GC=F", "usd"), ("Нафта WTI", "CL=F", "usd"),
         ("Дохідність 10Y США", "^TNX", "yield")]


def macro_lines():
    out = []
    for name, sym, kind in MACRO:
        d = safe("yahoo " + sym, lambda s=sym: get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(s)}?range=5d&interval=1d"))
        if not d:
            continue
        res = d["chart"]["result"][0]
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        if len(closes) < 2:
            continue
        last, prev = closes[-1], closes[-2]
        if kind == "yield":
            out.append(f"• {name}: {last:.2f}% ({last - prev:+.2f} п.п.)")
        elif kind == "usd":
            out.append(f"• {name}: ${last:,.2f} ({pct((last / prev - 1) * 100)})")
        else:
            out.append(f"• {name}: {last:,.2f} ({pct((last / prev - 1) * 100)})")
    return out


MAJOR = {"USD", "EUR", "GBP", "JPY", "CNY", "All"}


_CAL = {}


def _cal_events(state=None):
    """Weekly calendar; cached (the free mirror rate-limits aggressively)."""
    now = time.time()
    cache = state.get("cal_cache") if state is not None else _CAL.get("c")
    if cache and now - cache["ts"] < 3 * 3600:
        return cache["data"]
    try:
        data = get("https://nfs.faireconomy.media/ff_calendar_thisweek.json")
    except Exception:
        if cache:
            return cache["data"]
        raise
    c = {"ts": now, "data": data}
    if state is not None:
        state["cal_cache"] = c
    else:
        _CAL["c"] = c
    return data


def calendar_today_lines():
    today = datetime.now(KYIV).date()
    rows = []
    for e in _cal_events():
        if e.get("impact") != "High" or e.get("country") not in MAJOR:
            continue
        dt = datetime.fromisoformat(e["date"]).astimezone(KYIV)
        if dt.date() == today:
            rows.append((dt, e))
    rows.sort(key=lambda x: x[0])
    return [f"• {dt:%H:%M} {e['country']}: {e['title']}"
            + (f" (прогноз {e['forecast']}, було {e['previous']})" if e.get("forecast") or e.get("previous") else "")
            for dt, e in rows[:12]]


def earnings_today_lines():
    d = datetime.now(timezone.utc).date().isoformat()
    rows = get(f"https://api.nasdaq.com/api/calendar/earnings?date={d}")["data"]["rows"] or []

    def cap(r):
        try:
            return float(r["marketCap"].replace("$", "").replace(",", ""))
        except Exception:
            return 0.0
    rows = sorted(rows, key=cap, reverse=True)[:8]
    when = {"time-pre-market": "до відкриття", "time-after-hours": "після закриття", "time-not-supplied": ""}
    return [f"• {r['symbol']} ({r['name'][:28]}), {when.get(r.get('time'), '')}"
            + (f", EPS прогноз {r['epsForecast']}" if r.get("epsForecast") else "") for r in rows if cap(r) > 0]


def stocks_top_text():
    def pull(scr):
        q = get(f"https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved?scrIds={scr}&count=100")["finance"]["result"][0]["quotes"]
        q = [x for x in q if (x.get("marketCap") or 0) >= 2e9 and x.get("regularMarketChangePercent") is not None]
        return q[:10]

    def fmt(x):
        return f"{x['symbol']:<6} {x['regularMarketChangePercent']:+6.1f}%  ${x['regularMarketPrice']:,.2f}  {x.get('shortName', '')[:22]}"
    g, l = pull("day_gainers"), pull("day_losers")
    return ("📈 ТОП АКЦІЙ США ЗА ОСТАННЮ СЕСІЮ\n\n🟢 Зростання\n" + "\n".join(fmt(x) for x in g)
            + "\n\n🔴 Падіння\n" + "\n".join(fmt(x) for x in l)
            + "\n\nТільки компанії з капіталізацією від $2 млрд.")


def morning_brief(tg):
    parts = ["☀️ РАНКОВИЙ ОГЛЯД РИНКУ"]
    lines = (safe("crypto_mood", crypto_mood) or [])
    for fn in (stablecoins_line, tvl_line):
        x = safe(fn.__name__, fn)
        if x:
            lines.append(x)
    if lines:
        parts.append("🪙 КРИПТОРИНОК\n" + "\n".join(lines))
    m = safe("macro", macro_lines)
    if m:
        parts.append("🌍 МАКРО (останнє закриття)\n" + "\n".join(m))
    c = safe("calendar", calendar_today_lines)
    parts.append("📅 ВАЖЛИВІ ПОДІЇ СЬОГОДНІ (час за Києвом)\n" + ("\n".join(c) if c else "Важливих подій у календарі немає"))
    e = safe("earnings", earnings_today_lines)
    if e:
        parts.append("🧾 ЗВІТИ КОМПАНІЙ СЬОГОДНІ\n" + "\n".join(e))
    parts.append("ℹ️ Інформація, а не торгові сигнали.")
    tg("\n\n".join(parts))
    st = safe("stocks_top", stocks_top_text)
    if st:
        tg(st)


# ───────────────────────── Сповіщення під час перевірки ─────────────────────────

def calendar_reminders(tg, state):
    sent = state.setdefault("cal_sent", {})
    now = datetime.now(timezone.utc)
    for e in _cal_events(state):
        if e.get("impact") != "High" or e.get("country") not in MAJOR:
            continue
        dt = datetime.fromisoformat(e["date"]).astimezone(timezone.utc)
        mins = (dt - now).total_seconds() / 60
        key = f"{e['date']}|{e['country']}|{e['title']}"
        if 0 < mins <= 75 and key not in sent:
            sent[key] = time.time()
            tg(f"⏰ Через ~{round(mins)} хв ({dt.astimezone(KYIV):%H:%M} за Києвом): {e['country']} — {e['title']}\n"
               f"Прогноз: {e.get('forecast') or '—'} | Попередній: {e.get('previous') or '—'}\n"
               "Такі події часто дають різкі рухи ринку.")
    state["cal_sent"] = {k: v for k, v in sent.items() if time.time() - v < 3 * 86400}


SKIP = ("tradfi", "tokenized", "bstock", "equity", "x-perp", "perpetual", "futures", "collateral", "pre-ipo",
        "migration", "convert", "earn", "margin", "delist", "stock", "etf", "ptspy", "exchange os")


def _is_crypto_listing(title):
    low = title.lower()
    return not any(w in low for w in SKIP) and any(w in low for w in ("will list", "to list", "listing of", "will launch spot", "spot trading"))


def _listing_items():
    items = []
    d = safe("binance listings", lambda: get("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&catalogId=48&pageNo=1&pageSize=10"))
    for a in ((d or {}).get("data", {}).get("catalogs") or [{}])[0].get("articles", []):
        t = a["title"]
        if _is_crypto_listing(t):
            items.append(("Binance", f"bn{a['id']}", t, f"https://www.binance.com/en/support/announcement/{a['code']}"))
    d = safe("bybit listings", lambda: get("https://api.bybit.com/v5/announcements/index?locale=en-US&type=new_crypto&limit=10"))
    for a in ((d or {}).get("result") or {}).get("list", []):
        if _is_crypto_listing(a["title"]):
            items.append(("Bybit", "by" + a["url"], a["title"], a["url"]))
    d = safe("okx listings", lambda: get("https://www.okx.com/api/v5/support/announcements?annType=announcements-new-listings"))
    for blk in (d or {}).get("data", []):
        for a in blk.get("details", [])[:10]:
            if _is_crypto_listing(a["title"]):
                items.append(("OKX", "ok" + a["url"], a["title"], a["url"]))
    return items


def listings(tg, state):
    seen = state.get("list_seen")
    first = seen is None
    seen = seen or {}
    for ex, key, title, url in _listing_items():
        if key in seen:
            continue
        seen[key] = time.time()
        if not first:
            tg(f"🆕 Новий лістинг · {ex}\n{title}\n{url}\nНа оголошення про лістинг ціна монети часто різко росте.", url=url, title=title)
    state["list_seen"] = {k: v for k, v in seen.items() if time.time() - v < 14 * 86400}


def derivatives(tg, state):
    """Funding rate extremes and sharp open-interest moves (a sharp OI drop ≈ mass liquidations)."""
    now = time.time()
    oi_hist = state.setdefault("oi", {})
    cool = state.setdefault("deriv_alert", {})
    for sym in ("BTC", "ETH", "SOL"):
        inst = f"{sym}-USDT-SWAP"
        fr = float(get(f"https://www.okx.com/api/v5/public/funding-rate?instId={inst}")["data"][0]["fundingRate"])
        if abs(fr) >= 0.0005 and now - cool.get("f" + sym, 0) > 8 * 3600:
            cool["f" + sym] = now
            side = "лонги переплачують шортам (перегрів зростання, ризик обвалу)" if fr > 0 else "шорти переплачують лонгам (ризик різкого відскоку)"
            tg(f"📊 Funding {sym}: {fr * 100:+.3f}% за 8 год — {side}")
        oi = float(get(f"https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId={inst}")["data"][0]["oiUsd"])
        h = [x for x in oi_hist.get(sym, []) if now - x[0] < 6000] + [[now, oi]]
        oi_hist[sym] = h
        old = next((x for x in h if now - x[0] >= 2400), None)
        if old and now - cool.get("o" + sym, 0) > 2 * 3600:
            ch = (oi / old[1] - 1) * 100
            if ch <= -8 or ch >= 12:
                cool["o" + sym] = now
                what = ("Відкритий інтерес різко впав: ймовірні масові ліквідації позицій" if ch < 0
                        else "Відкритий інтерес різко зріс: у ринок заходить багато кредитного плеча")
                tg(f"⚡ {sym}: відкритий інтерес {pct(ch)} за ~{round((now - old[0]) / 60)} хв ({money(oi)})\n{what}.")


def hacks(tg, state):
    seen = state.get("hack_seen")
    first = seen is None
    seen = seen or {}
    data = sorted(get("https://api.llama.fi/hacks"), key=lambda x: x.get("date", 0), reverse=True)[:25]
    for h in data:
        key = f"{h.get('name')}|{h.get('date')}"
        if key in seen:
            continue
        seen[key] = time.time()
        if not first and (h.get("amount") or 0) >= 5e6 and time.time() - h.get("date", 0) < 14 * 86400:
            chains = ", ".join(h.get("chain") or [])[:60]
            tg(f"🚨 Злом: {h.get('name')} — втрати {money(h['amount'])}\nТип: {h.get('classification') or '—'}" + (f" | Мережа: {chains}" if chains else ""))
    state["hack_seen"] = {k: v for k, v in seen.items() if time.time() - v < 30 * 86400}


def run_checks(tg, state):
    for name, fn in (("calendar", calendar_reminders), ("listings", listings),
                     ("derivatives", derivatives), ("hacks", hacks)):
        safe(name, fn, tg, state)
