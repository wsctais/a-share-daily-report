#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A股收盘日报生成器（纯标准库，无第三方依赖）

数据源：腾讯行情 qt.gtimg.cn / 腾讯K线 web.ifzq.gtimg.cn
产出：
  public/index.html            自包含网页看板（直接双击也能看）
  public/data/YYYY-MM-DD.json  当日结构化数据
  public/reports/YYYY-MM-DD.md 当日文字日报

用法：python report.py
"""

import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(BASE, "public")
CST = timezone(timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


# ---------------- 工具 --------------------------

def http_get(url, retries=3, timeout=12):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001
            last = e
            if i < retries - 1:
                time.sleep(1.2 * (i + 1))
    raise RuntimeError("请求失败: %s (%s)" % (url, last))


def fnum(v, default=None):
    try:
        if v is None or v == "" or v == "-":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def norm_code(code):
    c = str(code).strip().lower()
    if c.startswith(("sh", "sz", "bj")):
        return c
    if c.isdigit():
        if c.startswith("6"):
            return "sh" + c
        if c.startswith(("0", "3")):
            return "sz" + c
        if c.startswith(("4", "8", "9")):
            return "bj" + c
    return c


def load_watchlist():
    path = os.path.join(BASE, "watchlist.json")
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    stocks = [{"code": norm_code(s["code"]), "name": s.get("name", "")} for s in cfg.get("stocks", [])]
    indices = [norm_code(c) for c in cfg.get("indices", [])]
    if not stocks:
        raise SystemExit("watchlist.json 里没有配置任何股票")
    return stocks, indices


# ---------------- 数据抓取 --------------------------

def fetch_quotes(codes):
    """批量取实时快照，返回 {code: fields(list)}"""
    out = {}
    for i in range(0, len(codes), 40):
        chunk = codes[i:i + 40]
        raw = http_get("https://qt.gtimg.cn/q=" + ",".join(chunk)).decode("gbk", "ignore")
        for line in raw.split(";"):
            line = line.strip()
            if not line.startswith("v_") or '="' not in line:
                continue
            key = line[2:line.index("=")]
            body = line.split('="', 1)[1].rstrip('"')
            fields = body.split("~")
            if len(fields) >= 33:
                out[key] = fields
    return out


def fetch_kline(code, count=130):
    """日线前复权：[date, open, close, high, low, volume]"""
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq"
           % (code, count))
    data = json.loads(http_get(url).decode("utf-8"))
    node = (data.get("data") or {}).get(code) or {}
    rows = node.get("qfqday") or node.get("day") or []
    result = []
    for r in rows:
        if len(r) < 6:
            continue
        try:
            result.append([r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])])
        except (TypeError, ValueError):
            continue
    return result


def ma(values, n):
    if len(values) < n:
        return None
    return sum(values[-n:]) / float(n)


# ---------------- 计算 --------------------------

def analyze_stock(item, quote_fields, kline):
    name = quote_fields[1] or item["name"]
    code = item["code"]
    price = fnum(quote_fields[3])
    prev = fnum(quote_fields[4])
    ts = quote_fields[30] or ""
    pct = fnum(quote_fields[32])
    if pct is None and price and prev:
        pct = (price - prev) / prev * 100.0
    amount_yi = None
    a = fnum(quote_fields[37])
    if a is not None:
        amount_yi = a / 10000.0
    turnover = fnum(quote_fields[38])

    closes = [r[2] for r in kline]
    highs = [r[3] for r in kline]
    lows = [r[4] for r in kline]
    vols = [r[5] for r in kline]

    # 用K线补齐最新价（盘中/接口异常时）
    if price is None and closes:
        price = closes[-1]
        ts = kline[-1][0].replace("-", "") + "150000"

    ma5, ma20, ma60 = ma(closes, 5), ma(closes, 20), ma(closes, 60)
    bias20 = (price - ma20) / ma20 * 100.0 if (price and ma20) else None

    def pct_change(n):
        if len(closes) <= n:
            return None
        base = closes[-1 - n]
        return (price - base) / base * 100.0 if base else None

    # 60日位置
    pos60 = None
    if len(closes) >= 60:
        lo, hi = min(lows[-60:]), max(highs[-60:])
        if hi > lo:
            pos60 = (price - lo) / (hi - lo) * 100.0

    # 20日新高（不含当日）
    high20_prev = max(highs[-21:-1]) if len(highs) >= 21 else None
    low20_prev = min(lows[-21:-1]) if len(lows) >= 21 else None

    # 量能：当日量 / 前5日均量
    vol_ratio = None
    today_vol = fnum(quote_fields[36])
    if today_vol and len(vols) >= 6:
        base_vol = sum(vols[-6:-1]) / 5.0
        if base_vol > 0:
            vol_ratio = today_vol / base_vol

    # 趋势与标签
    tags = []
    if ma5 and ma20 and ma60:
        if price > ma5 > ma20 > ma60:
            trend, trend_note = "多头排列", "均线依次向上，趋势结构完整"
        elif price < ma5 < ma20 < ma60:
            trend, trend_note = "空头排列", "均线依次向下，反弹需谨慎"
        elif price > ma20 and ma5 > ma20:
            trend, trend_note = "短线偏强", "站上20日线，短均线上穿"
        elif price < ma20 and ma5 < ma20:
            trend, trend_note = "短线走弱", "跌破20日线，短均线下压"
        else:
            trend, trend_note = "震荡", "多空纠缠，方向未明"
    else:
        trend, trend_note = "数据不足", "历史K线不够，无法判断均线结构"

    if high20_prev and price and price >= high20_prev:
        tags.append("创20日新高")
    if low20_prev and price and price <= low20_prev:
        tags.append("创20日新低")
    if vol_ratio is not None:
        if vol_ratio >= 1.6:
            tags.append("放量")
        elif vol_ratio <= 0.6:
            tags.append("缩量")
    c5 = pct_change(5)
    if c5 is not None and abs(c5) >= 8:
        tags.append("5日%s%.0f%%" % ("涨" if c5 > 0 else "跌", abs(c5)))

    # 一句话点评
    parts = ["%s收盘%s，%s%s%%。" % (name, fmt(price), "涨" if (pct or 0) >= 0 else "跌", fmt(abs(pct or 0)))]
    parts.append(trend_note + "。")
    if bias20 is not None and bias20 >= 8:
        parts.append("偏离20日线+%s%%，涨幅偏急，留意回踩。" % fmt(bias20))
    elif bias20 is not None and bias20 <= -8:
        parts.append("偏离20日线%s%%，短线超跌，等修复信号。" % fmt(bias20))
    if pos60 is not None and pos60 <= 20:
        parts.append("处于60日区间低位（%.0f%%位）。" % pos60)
    elif pos60 is not None and pos60 >= 85:
        parts.append("处于60日区间高位（%.0f%%位）。" % pos60)
    if vol_ratio is not None and vol_ratio >= 1.6 and (c5 or 0) > 0:
        parts.append("放量上行，资金有明显动作。")

    return {
        "code": code,
        "name": name,
        "price": round(price, 2) if price else None,
        "pct": round(pct, 2) if pct is not None else None,
        "amount_yi": round(amount_yi, 2) if amount_yi else None,
        "turnover": round(turnover, 2) if turnover else None,
        "ma5": round(ma5, 2) if ma5 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "ma60": round(ma60, 2) if ma60 else None,
        "bias20": round(bias20, 2) if bias20 is not None else None,
        "pos60": round(pos60, 1) if pos60 is not None else None,
        "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
        "chg5": round(c5, 2) if c5 is not None else None,
        "trend": trend,
        "tags": tags,
        "comment": "".join(parts),
        "spark": [round(x, 2) for x in closes[-20:]] if closes else [],
        "ts": ts,
    }


def fmt(v, d=2):
    if v is None:
        return "—"
    return ("%." + str(d) + "f") % v


# ---------------- 输出：Markdown --------------------------

def build_markdown(day, data):
    lines = []
    lines.append("# A股收盘日报 · %s" % day)
    lines.append("")
    lines.append("> 生成时间 %s（北京时间）｜数据源 腾讯行情" % data["generated_at"])
    if not data["is_today"]:
        lines.append(">")
        lines.append("> 本次为非交易日运行，展示最近一个交易日（%s）的收盘数据。" % day)
    lines.append("")

    lines.append("## 一、市场概览")
    lines.append("")
    lines.append("| 指数 | 点位 | 涨跌幅 | 成交额 |")
    lines.append("| --- | --- | --- | --- |")
    for idx in data["indices"]:
        lines.append("| %s | %s | %s%% | %s |" % (
            idx["name"], fmt(idx["price"]), fmt(idx["pct"]),
            (fmt(idx["amount_yi"], 0) + "亿") if idx.get("amount_yi") else "—"))
    lines.append("")
    st = data["stats"]
    lines.append("自选股 %d 只，上涨 %d 只、下跌 %d 只，平均涨跌幅 %s%%。"
                 % (st["count"], st["up"], st["down"], fmt(st["avg_pct"])))
    lines.append("")

    lines.append("## 二、自选股明细")
    lines.append("")
    lines.append("| 股票 | 收盘 | 涨跌幅 | MA20 | 偏离 | 量能 | 60日位置 | 结构 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for s in data["stocks"]:
        lines.append("| %s %s | %s | %s%% | %s | %s%% | %s | %s | %s |" % (
            s["name"], s["code"][2:], fmt(s["price"]), fmt(s["pct"]),
            fmt(s["ma20"]), fmt(s["bias20"]), (fmt(s["vol_ratio"]) + "×") if s["vol_ratio"] else "—",
            (fmt(s["pos60"], 0) + "%") if s["pos60"] is not None else "—", s["trend"],
        ))
    lines.append("")

    lines.append("## 三、逐只点评")
    lines.append("")
    for s in data["stocks"]:
        tag = ("　`" + "` `".join(s["tags"]) + "`") if s["tags"] else ""
        lines.append("**%s（%s）**%s" % (s["name"], s["code"][2:], tag))
        lines.append("")
        lines.append("- %s" % s["comment"])
        lines.append("- 成交额 %s，换手 %s%%" % (
            (fmt(s["amount_yi"]) + "亿") if s["amount_yi"] else "—",
            fmt(s["turnover"]) if s["turnover"] else "—"))
        lines.append("")

    lines.append("## 四、今日要点")
    lines.append("")
    for p in data["summary"]:
        lines.append("- %s" % p)
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("数据为公开行情接口自动抓取，仅供个人复盘记录，不构成投资建议。")
    lines.append("")
    return "\n".join(lines)


# ---------------- 输出：网页 --------------------------

HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>A股收盘日报</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0b0e14;color:#e6e9ef;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;line-height:1.5;padding:22px 16px 40px}
.wrap{max-width:1080px;margin:0 auto}
header{margin-bottom:20px}
h1{font-size:21px;font-weight:600;letter-spacing:.5px}
.meta{margin-top:6px;font-size:12px;color:#8b94a7}
.warn{display:inline-block;margin-top:10px;padding:4px 10px;border-radius:6px;background:#2a2113;color:#e0b35a;font-size:12px;border:1px solid #3d3018}
.indices{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:18px 0 22px}
.icard{background:#121722;border:1px solid #1e2532;border-radius:12px;padding:14px 16px}
.iname{font-size:12px;color:#8b94a7}
.ival{font-size:22px;font-weight:600;margin-top:6px;letter-spacing:-.3px}
.ipct{font-size:13px;margin-top:4px}
.iamt{font-size:11px;color:#6f7a8f;margin-top:6px}
.up{color:#ff5252}.down{color:#22c07a}.flat{color:#8b94a7}
h2{font-size:14px;color:#9aa4b8;font-weight:500;margin:26px 0 12px;letter-spacing:.5px}
.stocks{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.card{background:#121722;border:1px solid #1e2532;border-radius:14px;padding:16px}
.head{display:flex;align-items:baseline;gap:8px}
.nm{font-size:16px;font-weight:600}
.cd{font-size:11px;color:#6f7a8f}
.pct{margin-left:auto;font-size:14px;font-weight:600}
.mid{display:flex;align-items:flex-end;gap:12px;margin-top:10px}
.price{font-size:26px;font-weight:600;letter-spacing:-.5px}
.spark{flex:1;height:38px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:14px;padding-top:12px;border-top:1px solid #1b212d}
.cell label{display:block;font-size:11px;color:#6f7a8f}
.cell b{font-size:13px;font-weight:500;color:#cfd6e4}
.tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}
.tag{font-size:11px;padding:2px 8px;border-radius:999px;background:#1b2331;color:#8fb3ff;border:1px solid #263247}
.comment{margin-top:12px;font-size:12.5px;color:#9aa4b8;line-height:1.65}
.summary{background:#121722;border:1px solid #1e2532;border-radius:14px;padding:16px 18px}
.summary li{font-size:13px;color:#b8c0d0;margin-left:16px;margin-bottom:8px}
footer{margin-top:28px;font-size:11.5px;color:#5f6878;line-height:1.7}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>A股收盘日报 · <span id="day"></span></h1>
    <div class="meta" id="meta"></div>
    <div class="warn" id="warn" style="display:none"></div>
  </header>
  <div class="indices" id="indices"></div>
  <h2>自选股</h2>
  <div class="stocks" id="stocks"></div>
  <h2>今日要点</h2>
  <div class="summary"><ul id="summary"></ul></div>
  <footer>数据由公开行情接口自动抓取并计算，仅供个人复盘记录，不构成任何投资建议。<br>项目：每日北京时间 15:10 自动运行。</footer>
</div>
<script>
const D = __DATA__;
const f = (v,d) => (v===null||v===undefined||isNaN(v)) ? '—' : Number(v).toFixed(d===undefined?2:d);
const site = p => (p>0?'up':(p<0?'down':'flat'));
const sign = p => (p>0?'+':'');
document.getElementById('day').textContent = D.trade_date;
document.getElementById('meta').textContent = '生成时间 ' + D.generated_at + '（北京时间）';
if(!D.is_today){const w=document.getElementById('warn');w.style.display='inline-block';w.textContent='非交易日运行，展示最近一个交易日收盘数据';}

document.getElementById('indices').innerHTML = D.indices.map(function(i){
  return '<div class="icard"><div class="iname">'+i.name+'</div><div class="ival '+site(i.pct)+'">'+f(i.price)+'</div><div class="ipct '+site(i.pct)+'">'+sign(i.pct)+f(i.pct)+'%</div>'
    +(i.amount_yi? '<div class="iamt">成交 '+f(i.amount_yi,0)+' 亿</div>':'')+'</div>';
}).join('');

function spark(arr,color){
  if(!arr||arr.length<2) return '';
  const w=160,h=38,min=Math.min.apply(null,arr),max=Math.max.apply(null,arr),rng=(max-min)||1;
  const pts=arr.map(function(v,i){return (i/(arr.length-1)*w).toFixed(1)+','+(h-4-((v-min)/rng)*(h-8)).toFixed(1);}).join(' ');
  return '<svg class="spark" viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none"><polyline points="'+pts+'" fill="none" stroke="'+color+'" stroke-width="1.6" stroke-linejoin="round"/></svg>';
}

document.getElementById('stocks').innerHTML = D.stocks.map(function(s){
  const col = s.pct>0?'#ff5252':(s.pct<0?'#22c07a':'#8b94a7');
  const tags = s.tags.length? '<div class="tags">'+s.tags.map(function(t){return '<span class="tag">'+t+'</span>';}).join('')+'</div>' : '';
  return '<div class="card">'
    +'<div class="head"><span class="nm">'+s.name+'</span><span class="cd">'+s.code.slice(2)+'</span><span class="pct '+site(s.pct)+'">'+sign(s.pct)+f(s.pct)+'%</span></div>'
    +'<div class="mid"><span class="price '+site(s.pct)+'">'+f(s.price)+'</span>'+spark(s.spark,col)+'</div>'
    +'<div class="grid">'
    +'<div class="cell"><label>MA20</label><b>'+f(s.ma20)+'</b></div>'
    +'<div class="cell"><label>偏离20日线</label><b>'+sign(s.bias20)+f(s.bias20)+'%</b></div>'
    +'<div class="cell"><label>量能</label><b>'+(s.vol_ratio?f(s.vol_ratio)+'×':'—')+'</b></div>'
    +'<div class="cell"><label>60日位置</label><b>'+(s.pos60===null?'—':f(s.pos60,0)+'%')+'</b></div>'
    +'</div>'+tags
    +'<div class="comment">'+s.comment+'</div></div>';
}).join('');

document.getElementById('summary').innerHTML = D.summary.map(function(t){return '<li>'+t+'</li>';}).join('');
</script>
</body>
</html>
"""


# ---------------- 主流程 --------------------------

def main():
    stocks, indices = load_watchlist()
    codes = [s["code"] for s in stocks] + indices

    print("抓取行情快照：%d 只" % len(codes))
    quotes = fetch_quotes(codes)
    if not quotes:
        raise SystemExit("行情接口没有返回数据，可能是网络问题或接口变更")

    now = datetime.now(CST)
    today = now.strftime("%Y-%m-%d")

    idx_data = []
    for code in indices:
        q = quotes.get(code)
        if not q:
            continue
        price = fnum(q[3])
        pct = fnum(q[32])
        if pct is None and price and fnum(q[4]):
            pct = (price - fnum(q[4])) / fnum(q[4]) * 100.0
        ivol = fnum(q[37])
        idx_data.append({"name": q[1], "price": round(price, 2) if price else None,
                         "pct": round(pct, 2) if pct is not None else None,
                         "amount_yi": round(ivol / 10000.0, 0) if ivol else None})

    rows = []
    ts_list = []
    for s in stocks:
        q = quotes.get(s["code"])
        if not q:
            print("  跳过（无行情）：%s %s" % (s["name"], s["code"]))
            continue
        try:
            kline = fetch_kline(s["code"])
        except Exception as e:  # noqa: BLE001
            print("  K线获取失败 %s：%s" % (s["code"], e))
            kline = []
        row = analyze_stock(s, q, kline)
        rows.append(row)
        if q[30]:
            ts_list.append(q[30])
        print("  %s %s" % (row["name"], row["price"]))
        time.sleep(0.25)

    if not rows:
        raise SystemExit("没有成功获取任何股票数据")

    # 交易日判定：快照时间戳里的日期
    trade_date = today
    is_today = True
    if ts_list:
        latest = max(ts_list)
        if len(latest) >= 8:
            d = "%s-%s-%s" % (latest[0:4], latest[4:6], latest[6:8])
            trade_date = d
            is_today = (d == today)

    ups = [r for r in rows if (r["pct"] or 0) > 0]
    downs = [r for r in rows if (r["pct"] or 0) < 0]
    avg = sum([(r["pct"] or 0) for r in rows]) / len(rows)

    strongest = max(rows, key=lambda r: r["pct"] or -999)
    weakest = min(rows, key=lambda r: r["pct"] or 999)

    summary = []
    if idx_data:
        idx_txt = "、".join(["%s%s%%" % (i["name"], ("+" if (i["pct"] or 0) > 0 else "") + fmt(i["pct")) for i in idx_data])
        summary.append("指数：%s。" % idx_txt)
    summary.append("自选股平均涨跌幅 %s%%，%d 涨 %d 跌。" % (fmt(avg), len(ups), len(downs)))
    summary.append("最强 %s（%s%%），最弱 %s（%s%%）。"
                   % (strongest["name"], fmt(strongest["pct"]), weakest["name"], fmt(weakest["pct"])))
    weak_trend = [r["name"] for r in rows if r["trend"] in ("短线走弱", "空头排列")]
    strong_trend = [r["name"] for r in rows if r["trend"] in ("多头排列", "短线偏强")]
    if strong_trend:
        summary.append("结构偏强：%s。" % "、".join(strong_trend))
    if weak_trend:
        summary.append("结构偏弱：%s，留意均线压力。" % "、".join(weak_trend))
    vol_names = [r["name"] for r in rows if "放量" in r["tags"]]
    if vol_names:
        summary.append("放量个股：%s，资金关注度提升。" % "、".join(vol_names))
    high_names = [r["name"] for r in rows if "创20日新高" in r["tags"]]
    if high_names:
        summary.append("创20日新高：%s。" % "、".join(high_names))

    data = {
        "trade_date": trade_date,
        "generated_at": now.strftime("%Y-%m-%d %H:%M"),
        "is_today": is_today,
        "indices": idx_data,
        "stocks": rows,
        "summary": summary,
        "stats": {"count": len(rows), "up": len(ups), "down": len(downs), "avg_pct": round(avg, 2)},
    }

    os.makedirs(os.path.join(PUBLIC, "data"), exist_ok=True)
    os.makedirs(os.path.join(PUBLIC, "reports"), exist_ok=True)

    with open(os.path.join(PUBLIC, "data", trade_date + ".json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    md = build_markdown(trade_date, data)
    with open(os.path.join(PUBLIC, "reports", trade_date + ".md"), "w", encoding="utf-8") as f:
        f.write(md)

    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DATA__", payload)
    with open(os.path.join(PUBLIC, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    print("\n完成：%s" % trade_date)
    print("  网页  public/index.html")
    print("  数据  public/data/%s.json" % trade_date)
    print("  日报  public/reports/%s.md" % trade_date)


if __name__ == "__main__":
    main()
