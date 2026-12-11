"""中证国信价值全收益（H21052）：日线 + 三角周期图。

口径与 main.py 里其他指数基本一致：
    基线  = 5% 分位回归（对数直线），直线定在「历史上只有 5% 的交易日低于它」
    分位  = 当前「价格 / 基线 − 1」在全部交易日偏离中的百分位，越低越便宜

**唯一不同**：拟合时剔除 2008-2009 年跌到基线以下的那段（2008-08-11 ~ 2009-03-18 共 139 天）。
2008-11 的 465 比全样本 5% 分位线还低 29.5%，这个坑会把线拽低、把斜率顶高（12.46%）。
剔除后年化 11.41%，当前分位从 17% 回到 32%，更贴近「常态年份底部」。

H21052 是 931052（中证国信价值）的全收益版本，含股息再投；价格指数是 931052。
数据源：中证指数官网 index-perf 接口，一次取全历史，之后每次只补最近 10 天。

注：CSV 里 2000-01-01 只有一条指数基日的 1,000 点，与 2007-07 之后的数据之间
断了 7 年，拟合前会丢掉这种孤立起点（否则那 7 年空白会把基线斜率带偏）。

运行：python guosen_value.py
输出：终端读数 + 同目录 国信价值.png / 国信价值.pdf
"""
import csv
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import date, datetime as dt, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter, LogLocator, NullFormatter

BASE = Path(__file__).resolve().parent
CSV_PATH = BASE / "csi_H21052_daily.csv"
PNG = BASE / "国信价值.png"
PDF = BASE / "国信价值.pdf"

CODE = "H21052"
API = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.csindex.com.cn/"}
BASE_Q = 0.05

# 拟合时剔除的窗口：2008-2009 年那段跌到基线以下的点（用户定的口径）。
# 2008-11 的 465 比全样本 5% 分位线还低 29.5%，是整个样本最深的坑；它把线往下压、
# 把斜率往上顶（12.46% → 剔除后 11.41%）。这段不参与拟合，线更贴近常态底部。
DROP_WINDOW = (dt(2008, 6, 1), dt(2009, 12, 31))

plt.rcParams.update({
    "font.sans-serif": ["Microsoft YaHei", "SimHei"],
    "font.family": "sans-serif",
    "axes.unicode_minus": False,
    "figure.dpi": 110,
    "savefig.dpi": 200,
})

# 底/顶交替；最后一个底为“本轮已知低点、未确认”。五个三角形，从 2008 大底起。
TURNS = [("2008-11-04", "low"), ("2010-11-10", "high"), ("2012-12-03", "low"),
         ("2015-06-12", "high"), ("2016-01-28", "low"), ("2018-01-26", "high"),
         ("2018-10-18", "low"), ("2021-09-13", "high"), ("2022-10-31", "low"),
         ("2026-03-02", "high"), ("2026-06-26", "low")]

# 每个三角形的时间标签位置（数据坐标）
CYCLE_POS = [(dt(2010, 11, 1), 560), (dt(2014, 7, 1), 780), (dt(2017, 6, 1), 1150),
             (dt(2020, 10, 1), 1600), (dt(2024, 8, 1), 2400)]

C_LINE = "#2f5d8a"
C_RED = "#c00000"
C_FIT = "#8b0000"
C_PEAK = "#4d4d4d"
C_ZIG = "#8f98a3"
C_GRID = "#d9d9d9"
C_TXT = "#3a3a3a"


# ------------------------------------------------------------------ 取数
def _get(params, timeout=8, retries=2):
    full = f"{API}?{urllib.parse.urlencode(params)}"
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(full, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.5 * (i + 1))
    raise last


def _norm_date(s):
    s = str(s)[:10]
    return s if "-" in s else f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def fetch_range(start, end):
    """抓 [start, end] 的日线，返回 {date_str: close}。"""
    txt = _get({"indexCode": CODE, "startDate": start, "endDate": end})
    rows = (json.loads(txt) or {}).get("data") or []
    out = {}
    for r in rows:
        d = _norm_date(r.get("tradeDate"))
        c = r.get("close")
        if d and c is not None:
            out[d] = float(c)
    return out


# 实时点位：腾讯行情（GBK 文本）。H21052 是中证官网编码，腾讯没有；
# 用跟踪它的 ETF（512040 价值ETF富国，标的即中证国信价值 931052）
# 当日涨跌幅折算指数点位，口径与价值100、成长100 相同。
QUOTE_SYMBOLS = ["sh512040"]
QUOTE_URL = "https://qt.gtimg.cn/q={}"
QUOTE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}


def fetch_quote():
    """腾讯实时行情（ETF 代理），返回 (code, date, price, prev_close, hhmm)；失败抛异常。"""
    last_err = None
    for code in QUOTE_SYMBOLS:
        try:
            req = urllib.request.Request(QUOTE_URL.format(code), headers=QUOTE_HEADERS)
            with urllib.request.urlopen(req, timeout=15) as r:
                txt = r.read().decode("gbk", "ignore")
            if '"' not in txt:
                raise ValueError("腾讯接口无数据")
            f = txt.split('"')[1].split("~")
            if len(f) < 33 or not f[3] or not f[4]:
                raise ValueError("腾讯接口无数据")
            price, prev = float(f[3]), float(f[4])
            if price <= 0 or prev <= 0:
                raise ValueError("腾讯行情价格异常")
            d = dt.strptime(f[30][:8], "%Y%m%d").date()
            return code, d, price, prev, f[30][8:12]
        except Exception as e:  # noqa: BLE001
            last_err = f"{code}: {type(e).__name__}: {e}"
    raise ValueError(last_err or "腾讯接口无数据")


def fill_live(rows):
    """日线还没更新到当天时，用腾讯行情（ETF 涨跌幅）把序列顺延到当天。

    返回 (rows, live_info or None)。
    """
    last_d, last_close = rows[-1][0].date(), rows[-1][1]
    try:
        code, qd, etf, prev, qt = fetch_quote()
    except Exception as e:  # noqa: BLE001
        print(f"[警告] 实时点位获取失败（{type(e).__name__}: {e}），只用日线")
        return rows, None
    if qd <= last_d:
        return rows, None
    if (qd - last_d).days > 5:
        print(f"[警告] 日线停在 {last_d}，实时已是 {qd}（隔 {(qd - last_d).days} 天），跳过顺延，先补日线")
        return rows, None

    chg = etf / prev - 1
    qp = last_close * (1 + chg)          # ETF 涨跌幅折算成指数点位
    out = list(rows) + [(dt(qd.year, qd.month, qd.day), qp)]
    live = {"date": qd, "price": qp, "time": qt, "nav_date": last_d,
            "days": 1, "intraday": qt < "1500", "proxy": code[-6:]}
    tag = "盘中" if live["intraday"] else "收盘价（日线未出）"
    print(f"日线截至 {last_d}，用腾讯 {code[-6:]} {etf:.3f}（{chg:+.2%}）折算，"
          f"顺延 1 天：{qd} {tag} {qp:,.2f}")
    return out, live


def read_csv():
    with CSV_PATH.open(encoding="utf-8-sig") as f:
        return {r["date"][:10]: float(r["close"]) for r in csv.DictReader(f)
                if r.get("close") not in (None, "")}


def write_csv(data):
    with CSV_PATH.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["date", "close"])
        for d in sorted(data):
            w.writerow([d, data[d]])


def load():
    """返回 [(datetime, close)]；本地缺数据时全量抓，有数据时只补最近 10 天。"""
    local = read_csv() if CSV_PATH.exists() else []

    if len(local) < 800:
        print(f"{CSV_PATH.name} 不存在或只有 {len(local)} 行，全量抓取 ...")
        end = (date.today() + timedelta(days=3650)).strftime("%Y-%m-%d")
        data = fetch_range("2000-01-01", end)
        if len(data) < 800:
            raise SystemExit(f"只取到 {len(data)} 行，中证接口异常")
        write_csv(data)
        print(f"已保存 {CSV_PATH.name}（{len(data)} 行，截至 {max(data)}）")
    else:
        last = max(local)
        now = dt.now()
        tmin = now.hour * 60 + now.minute
        in_session = now.weekday() < 5 and 9 * 60 + 30 <= tmin < 15 * 60
        fresh_enough = last >= (date.today() - timedelta(days=3)).isoformat()
        # 盘中（9:30–15:00）数据还在变，必须联网取最新；盘后当天收盘价已定、
        # 盘前/周末本地就是最近数据时，才用缓存，避免对中证接口高频请求。
        # 盘中本地只缺今天时也不请求中证接口，今天由 ETF(512040) 折算补齐；
        # 缺得更多才联网。收盘后当天收盘价已定、盘前/周末本地就是最近数据时同样用缓存。
        settled = (in_session and fresh_enough) or (
            not in_session and (
                (tmin >= 15 * 60 and last >= date.today().isoformat())
                or ((tmin < 9 * 60 + 30 or now.weekday() >= 5) and fresh_enough)
            )
        )
        if settled:
            data = local
            print(f"数据已是最新（{last}，共 {len(local)} 行）")
        else:
            start = (dt.strptime(last, "%Y-%m-%d") - timedelta(days=10)).strftime("%Y-%m-%d")
            end = (date.today() + timedelta(days=3650)).strftime("%Y-%m-%d")
            try:
                recent = fetch_range(start, end)
                data = dict(local)
                data.update(recent)
                write_csv(data)
                added = len([d for d in data if d > last])
                if added:
                    print(f"数据更新：补 {added} 个交易日 → 共 {len(data)} 行（截至 {max(data)}）")
                else:
                    print(f"数据已是最新（{last}，共 {len(data)} 行）")
            except Exception as e:  # noqa: BLE001
                print(f"[警告] 联网检查失败（{type(e).__name__}: {e}），改用本地数据，截至 {last}")
                data = local

    series = [(dt.strptime(d, "%Y-%m-%d"), c) for d, c in sorted(data.items())]
    # 丢掉与后一条断层超过 1 年的孤立起点（H21052 的 2000-01-01 基日只有一条）
    while len(series) > 1 and (series[1][0] - series[0][0]).days > 365:
        series.pop(0)
    return series


# ------------------------------------------------------------------ 拟合
def years(a, b):
    return (b - a).days / 365.25


def fit_quantile(xs, ys, q=BASE_Q):
    """一次项分位回归：返回 (截距 a, 斜率 b)，使残差 y − a − b·x 的 q 分位落在 0。"""
    def solve(b):
        r = sorted(y - b * x for x, y in zip(xs, ys))
        n = len(r)
        pos = q * (n - 1)
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        a = r[lo] + (r[hi] - r[lo]) * (pos - lo)
        return a, sum((ri - a) * (q - (1.0 if ri < a else 0.0)) for ri in r)

    lo, hi = 0.0, 0.30
    gr = (math.sqrt(5) - 1) / 2
    c, d = hi - gr * (hi - lo), lo + gr * (hi - lo)
    fc, fd = solve(c)[1], solve(d)[1]
    for _ in range(40):
        if fc < fd:
            hi, d, fd = d, c, fc
            c = hi - gr * (hi - lo)
            fc = solve(c)[1]
        else:
            lo, c, fc = c, d, fd
            d = lo + gr * (hi - lo)
            fd = solve(d)[1]
    b = (lo + hi) / 2
    return solve(b)[0], b


_MASK_CACHE = {}


def _iter_mask(series):
    """迭代剔除 DROP_WINDOW 内跌到拟合线以下的点；返回保留掩码。

    先全样本拟合，把窗口内低于线的点去掉再拟合，直到窗口内没有线下点。
    """
    key = (series[0][0], series[-1][0], len(series))
    if key in _MASK_CACHE:
        return _MASK_CACHE[key]
    t0 = series[0][0]
    xs = [years(t0, d) for d, _ in series]
    ys = [math.log(v) for _, v in series]
    mask = [True] * len(series)
    for _ in range(10):
        a, b = fit_quantile([x for x, m in zip(xs, mask) if m],
                            [y for y, m in zip(ys, mask) if m])
        new = [True] * len(series)
        for i, (x, y, (d, _)) in enumerate(zip(xs, ys, series)):
            new[i] = not (DROP_WINDOW[0] <= d <= DROP_WINDOW[1] and y < a + b * x)
        if new == mask:
            break
        mask = new
    _MASK_CACHE[key] = mask
    return mask


def fit_baseline(series):
    """series: [(date, value)] → 基线 (截距 a, 斜率 b)，x 以首日为原点（年）。

    5% 分位回归，但 2008-2009 那段跌到线下的点不参与拟合（见 DROP_WINDOW）。
    """
    t0 = series[0][0]
    mask = _iter_mask(series)
    xs = [years(t0, d) for d, _ in series]
    ys = [math.log(v) for _, v in series]
    return fit_quantile([x for x, m in zip(xs, mask) if m],
                        [y for y, m in zip(ys, mask) if m])


def _kept_series(series):
    """与拟合同口径的样本：剔除 DROP_WINDOW 内跌到线下的点，用于分位统计。"""
    mask = _iter_mask(series)
    return [s for s, m in zip(series, mask) if m]


# ------------------------------------------------------------------ 主图
def main():
    series = load()
    close = dict(series)
    t0 = series[0][0]
    last_date, last_close = series[-1]

    missing = [ds for ds, _ in TURNS if dt.strptime(ds, "%Y-%m-%d") not in close]
    if missing:
        raise SystemExit(f"数据缺少这些日期：{missing}")

    turns = [(dt.strptime(ds, "%Y-%m-%d"), close[dt.strptime(ds, "%Y-%m-%d")], kind)
             for ds, kind in TURNS]

    a, b = fit_baseline(series)
    ann = (math.exp(b) - 1) * 100

    def line_at(d):
        return math.exp(a + b * years(t0, d))

    line_today = line_at(last_date)
    gap = (last_close / line_today - 1) * 100
    drop_to_line = (line_today / last_close - 1) * 100

    dev_hist = [(v / line_at(d) - 1) * 100 for d, v in _kept_series(series)]
    pct_rank = 100.0 * sum(1 for x in dev_hist if x <= gap) / len(dev_hist)
    dev_min, dev_max = min(dev_hist), max(dev_hist)
    dev_med = sorted(dev_hist)[len(dev_hist) // 2]

    t_years = math.log(last_close / line_today) / b if last_close > line_today else 0.0
    catch_date = last_date + timedelta(days=int(round(t_years * 365.25)))
    catch_months = t_years * 12
    catch_price = line_at(catch_date)

    x_left = series[0][0] - timedelta(days=45)
    x_right = dt(2029, 6, 30)

    fig, ax = plt.subplots(figsize=(15, 8.4))
    fig.subplots_adjust(left=0.065, right=0.985, top=0.845, bottom=0.10)

    # 每个三角形下跌阶段的背景色（最后一轮颜色浅，表示未确认）
    n_tri = (len(turns) - 1) // 2
    for i in range(1, len(turns) - 1, 2):
        alpha = 0.03 if i >= len(turns) - 2 else 0.05
        ax.axvspan(turns[i][0], turns[i + 1][0], color=C_RED, alpha=alpha, zorder=0, lw=0)

    ax.plot([d for d, _ in series], [c for _, c in series], color=C_LINE, lw=1.1, zorder=3,
            label="中证国信价值全收益 收盘")

    ax.plot([t[0] for t in turns], [t[1] for t in turns], color=C_ZIG, lw=1.15,
            ls=(0, (5, 3)), zorder=2.6, alpha=0.9)

    ax.plot([x_left, x_right], [line_at(x_left), line_at(x_right)], color=C_FIT, lw=2.3,
            zorder=4, solid_capstyle="round",
            label=f"5% 分位基线（剔除 2008-09 线下点，年化 +{ann:.1f}%）")

    for d, v, kind in turns:
        if kind == "low":
            ax.scatter([d], [v], s=62, color=C_RED, zorder=5, edgecolor="white", linewidth=1.4)
        else:
            ax.scatter([d], [v], s=58, marker="^", color=C_PEAK, zorder=5,
                       edgecolor="white", linewidth=1.2)

    # 顶部：点位 + 涨幅
    for i, (d, v, kind) in enumerate(turns):
        if kind != "high":
            continue
        gain = (v / turns[i - 1][1] - 1) * 100
        ax.annotate(f"{d.date()}　{v:,.0f}\n↑ +{gain:.0f}%", xy=(d, v),
                    xytext=(0, 22), textcoords="offset points", fontsize=8.0, color=C_PEAK,
                    ha="center", va="bottom", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#cfcfcf", lw=0.7, alpha=0.96),
                    arrowprops=dict(arrowstyle="-", color="#bdbdbd", lw=0.6, shrinkA=0, shrinkB=3))

    # 底部：点位 + 跌幅
    lows = [i for i, (_, _, k) in enumerate(turns) if k == "low"]
    bot_pos = [((18, -16), "left"), ((-18, -26), "right"), ((-18, -28), "right"),
               ((-18, -28), "right"), ((-18, -28), "right")]
    for j, idx in enumerate(lows):
        d, v, _ = turns[idx]
        if j == 0:
            txt = f"{d.date()}　{v:,.0f}\n首个低点（基期 1,000）"
        elif j == len(lows) - 1:
            loss = (v / turns[idx - 1][1] - 1) * 100
            txt = f"{d.date()}　{v:,.0f}\n↓ {loss:.0f}%（未确认）"
            ax.annotate(txt, xy=(d, v), xytext=(dt(2027, 2, 1), 6600), textcoords="data",
                        fontsize=8.0, color=C_RED, ha="left", va="center", zorder=6,
                        linespacing=1.35,
                        bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#e8b4b4", lw=0.7, alpha=0.96),
                        arrowprops=dict(arrowstyle="-", color="#e0a0a0", lw=0.6, shrinkA=0, shrinkB=4))
            continue
        else:
            loss = (v / turns[idx - 1][1] - 1) * 100
            txt = f"{d.date()}　{v:,.0f}\n↓ {loss:.0f}%"
        (dx, dy), ha = bot_pos[j]
        ax.annotate(txt, xy=(d, v), xytext=(dx, dy), textcoords="offset points",
                    fontsize=8.0, color=C_RED, ha=ha, va="top", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#e8b4b4", lw=0.7, alpha=0.96),
                    arrowprops=dict(arrowstyle="-", color="#e0a0a0", lw=0.6, shrinkA=0, shrinkB=4))

    # 每个三角形的时间跨度
    for i in range(n_tri):
        d0, _, _ = turns[2 * i]
        d1, _, _ = turns[2 * i + 2]
        px, py = CYCLE_POS[i]
        ax.text(px, py, f"{d0.strftime('%Y-%m')} → {d1.strftime('%Y-%m')}　{years(d0, d1):.1f} 年",
                fontsize=7.9, color="#4a4a4a", ha="center", va="center", zorder=7,
                bbox=dict(boxstyle="round,pad=0.26", fc="#f7f9fc", ec="#cdd8e6", lw=0.7, alpha=0.95))

    # 当前点位
    ax.scatter([last_date], [last_close], s=42, facecolor="white", edgecolor="#6f6f6f",
               zorder=8, linewidth=1.4)
    ax.annotate(f"当前 {last_close:,.0f}（{last_date.date()}）\n"
                f"较基线 {gap:+.1f}%｜历史 {pct_rank:.0f}% 分位\n"
                f"跌到基线还需 {drop_to_line:.1f}%\n"
                f"价格不动约 {catch_months:.0f} 个月追平（{catch_date.strftime('%Y-%m')}）",
                xy=(last_date, last_close), xytext=(dt(2027, 1, 1), 2200),
                textcoords="data", fontsize=7.8, color="#3a3a3a", ha="left", va="center", zorder=9,
                linespacing=1.4,
                bbox=dict(boxstyle="round,pad=0.35", fc="white", ec="#c9d3df", lw=0.8),
                arrowprops=dict(arrowstyle="-", color="#c9c9c9", lw=0.8, shrinkA=2, shrinkB=4))

    # 被套时间：从现价画一条水平虚线到基线追平的位置
    ax.plot([last_date, catch_date], [last_close, last_close], color="#9aa0a6", lw=1.0,
            ls=(0, (2, 3)), zorder=6)
    ax.scatter([catch_date], [catch_price], s=46, marker="D", facecolor="white",
               edgecolor=C_FIT, linewidth=1.4, zorder=8)
    ax.text(catch_date + timedelta(days=10), catch_price * 0.955,
            f"基线追平 {catch_date.strftime('%Y-%m')}", fontsize=7.6, color=C_FIT,
            ha="left", va="top", zorder=9)

    # 偏离分位的说明（右下角空白处）
    ax.text(0.52, 0.035,
            f"偏离分位（{series[0][0].strftime('%Y-%m')} 起）：逐日算「价格/基线−1」，"
            f"当前 {gap:+.1f}% 排在 {pct_rank:.0f}% 分位\n"
            f"（历史区间 {dev_min:+.0f}% ~ {dev_max:+.0f}%，中位 {dev_med:+.0f}%；"
            f"2008-09 线下点不参与拟合与分位）",
            transform=ax.transAxes, fontsize=7.6, color="#7a7a7a", ha="left", va="bottom",
            zorder=9, linespacing=1.4)

    ax.set_yscale("log")
    ax.set_ylim(380, 8200)
    ax.set_xlim(x_left, x_right)
    ax.yaxis.set_major_locator(FixedLocator([400, 500, 700, 1000, 1500, 2000, 3000, 4000, 5000, 6000, 8000]))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, p: f"{v:,.0f}"))
    ax.yaxis.set_minor_locator(LogLocator(base=10, subs=(2, 3, 4, 5, 6, 7, 8, 9)))
    ax.yaxis.set_minor_formatter(NullFormatter())
    ax.xaxis.set_major_locator(mdates.YearLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.tick_params(axis="x", labelsize=9.5, colors=C_TXT)
    ax.tick_params(axis="y", labelsize=9.5, colors=C_TXT)
    ax.grid(axis="y", which="major", color=C_GRID, lw=0.7, ls="--", zorder=0)
    ax.grid(axis="y", which="minor", color="#ececec", lw=0.45, ls=":", zorder=0)
    ax.grid(axis="x", which="major", color="#efefef", lw=0.6, zorder=0)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#9a9a9a")

    ax.set_ylabel("指数点位（对数坐标）", fontsize=10.5, color=C_TXT, labelpad=10)
    ax.set_title("中证国信价值全收益（H21052）：五个沿基线上行的三角形，第五个尚未确认",
                 fontsize=16, color="#1f4e79", fontweight="bold", loc="left", pad=40)
    ax.text(0.0, 1.02,
            f"{series[0][0].date()} ~ {last_date.date()}｜底→顶→底 用虚线连接；"
            f"第五轮下跌进行中、低点未确认｜基线年化 +{ann:.1f}%"
            f"（拟合剔除 2008-09 跌到线下的 139 天）",
            transform=ax.transAxes, fontsize=9.0, color="#5a5a5a")
    ax.legend(loc="upper left", fontsize=8.9, frameon=True, framealpha=0.95,
              edgecolor="#cfcfcf", borderpad=0.7)

    fig.text(0.065, 0.024, "数据来源：中证指数官网（csindex.com.cn）H21052 全收益日行情　·　绘图：Python / Matplotlib",
             fontsize=8.4, color="#7a7a7a")

    fig.savefig(PNG, facecolor="white")
    fig.savefig(PDF, facecolor="white")
    print(f"saved {PNG.name} / {PDF.name}")
    print(f"基线年化 {ann:.2f}%｜当前 {last_close:.2f}（{last_date.date()}），"
          f"较基线 {gap:+.1f}%（历史 {pct_rank:.0f}% 分位），"
          f"跌到基线 {drop_to_line:.1f}%，价格不动 {catch_months:.0f} 个月追平（{catch_date.strftime('%Y-%m')}）")


if __name__ == "__main__":
    main()
