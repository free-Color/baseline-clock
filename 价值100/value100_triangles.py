"""国证价值100（980081）三角形周期图

与成长100同款画法：对数坐标、大底基线、底→顶→底虚线三角形、每轮下跌背景色。
四个三角形（第四个尚未确认）：
2013-06-27(834) → 2015-06-12(2330) → 2016-01-28(1372)
2016-01-28(1372) → 2018-02-02(2872) → 2019-01-03(2003)
2019-01-03(2003) → 2021-09-13(3230) → 2022-10-31(2488)
2022-10-31(2488) → 2026-03-12(4965) → 2026-06-30(4118，未确认)

基线：全样本 5% 分位回归的对数直线（不挑低点，直线定在「历史上只有 5% 的交易日
低于它」的位置），年化随全样本自洽，不再依赖挑哪几个回撤低点。
图上另标注：当前价相对基线的偏离及其历史分位、以及「价格不动、基线多久追上现价」的被套时间。

依赖：matplotlib。数据：同目录 cni_980081_daily.csv。
盘中：国证日线当天不出，用跟踪同一指数的 ETF（腾讯行情）当日涨跌幅折算当天点位顺延；
      日线口径仍只存国证官网收盘价，CSV 不写入折算值。
运行：python value100_triangles.py
输出：同目录 价值100_三角形周期.png / .pdf
"""
import csv
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from datetime import datetime as dt
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter, LogLocator, NullFormatter

BASE = Path(__file__).resolve().parent
CSV_PATH = BASE / "cni_980081_daily.csv"
PNG = BASE / "价值100.png"
PDF = BASE / "价值100.pdf"

plt.rcParams.update({
    "font.sans-serif": ["Microsoft YaHei", "SimHei"],
    "font.family": "sans-serif",
    "axes.unicode_minus": False,
    "figure.dpi": 110,
    "savefig.dpi": 200,
})

# 底/顶交替；最后一个底为“本轮已知低点、未确认”
TURNS = [("2013-06-27", "low"), ("2015-06-12", "high"), ("2016-01-28", "low"),
         ("2018-02-02", "high"), ("2019-01-03", "low"), ("2021-09-13", "high"),
         ("2022-10-31", "low"), ("2026-03-12", "high"), ("2026-06-30", "low")]

# 基线的口径：全样本「5% 分位回归」的对数直线。
# 旧做法是手挑 7 个回撤低点做最小二乘；现在不挑点——直线定在「历史上只有 5% 的
# 交易日价格低于它」的位置，底部自己贴着线走。低点选谁不选谁不再改变结论。
BASE_Q = 0.05

C_LINE = "#2f5d8a"
C_RED = "#c00000"
C_FIT = "#8b0000"
C_PEAK = "#4d4d4d"  
C_ZIG = "#8f98a3"
C_GRID = "#d9d9d9"
C_TXT = "#3a3a3a"

# 每个三角形的时间标签位置（数据坐标）
CYCLE_POS = [(dt(2014, 8, 1), 2150), (dt(2017, 6, 1), 2600),
             (dt(2020, 7, 1), 3100), (dt(2025, 4, 1), 4300)]


API = "http://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"

# 实时点位：腾讯行情（qt.gtimg.cn，GBK 文本）。
# 980081 是国证自有编码，腾讯只覆盖交易所挂牌的指数（399xxx），没有 980081；
# 因此用跟踪同一指数的 ETF 当日涨跌幅折算成指数点位：
#     今日点位 ≈ 最后一个收盘 × (1 + ETF 涨跌幅)
# 候选按跟踪偏差排序（近 3 个月日涨跌幅 vs 指数 MAE：159096 约 0.12%、159263 约 0.13%），
# 取第一只取数成功的；日线口径仍是国证官网收盘。
# 12-14：159263（易方达）在 12-11 指数调仓后掉队约 1 个点，持仓已换 158043（南方，同指数），
# 折算首选改 158043，159263 降为兜底。
QUOTE_SYMBOLS = ["sz158043", "sz159096", "sz159263", "sz159037", "sz158001"]
QUOTE_URL = "https://qt.gtimg.cn/q={}"
QUOTE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}



def fetch_range(start, end):
    """抓 [start, end] 的日线，返回 [(datetime, close)]；网络异常直接抛出。"""
    q = urllib.parse.urlencode({"indexCode": "980081", "startDate": start,
                                "endDate": end, "frequency": "day"})
    req = urllib.request.Request(f"{API}?{q}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = json.loads(r.read().decode("utf-8"))
    rows = [(dt.strptime(x[0][:10], "%Y-%m-%d"), float(x[1]))
            for x in (data.get("data") or {}).get("data") or []]
    return sorted(rows)


def fetch_full():
    """全量：大区间 + 最近 60 天（接口对长区间只回到较早日期，尾部要单独补）。"""
    today = date.today().isoformat()
    rows = fetch_range("2000-01-01", today)
    rows += fetch_range((date.today() - timedelta(days=60)).isoformat(), today)
    return sorted(dict(rows).items())


def fetch_quote():
    """腾讯实时行情（ETF 代理），返回 (code, date, price, prev_close, hhmm)；失败抛异常。

    字段（~ 分隔）：3=现价、4=昨收、30=时间戳 yyyyMMddHHmmss。
    """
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

    只追加“当天”这一根；中间缺的交易日由 load() 的日线增量补齐。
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
    uniq = {}
    with CSV_PATH.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            try:
                uniq[dt.strptime(r["date"][:10], "%Y-%m-%d")] = float(r["close"])
            except (ValueError, KeyError):
                continue
    return sorted(uniq.items())


def write_csv(rows):
    with CSV_PATH.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["date", "close"])
        for d, c in rows:
            w.writerow([d.strftime("%Y-%m-%d"), c])


def load():
    """读本目录 CSV，并在每次运行时自动检查/补齐最新数据：

    - 文件缺失或行数太少  → 全量抓取（重试 3 次）
    - 已有数据            → 只抓最近 30 天，与本地最后日期比对，缺几天补几天
    - 联网失败            → 只报警告，继续用本地数据（不会让脚本跑不起来）
    """
    local = read_csv() if CSV_PATH.exists() else []

    if len(local) < 800:
        reason = "不存在" if not local else f"只有 {len(local)} 行"
        print(f"{CSV_PATH.name} {reason}，全量抓取 ...")
        last_err = ""
        for i in range(3):
            try:
                rows = fetch_full()
                if len(rows) >= 800:
                    write_csv(rows)
                    print(f"已保存 {CSV_PATH}（{len(rows)} 行，截至 {rows[-1][0].date()}）")
                    return rows
                last_err = f"只取到 {len(rows)} 行"
            except Exception as e:  # noqa: BLE001
                last_err = f"{type(e).__name__}: {e}"
            print(f"  第 {i + 1} 次抓取失败：{last_err}")
            time.sleep(2)
        raise SystemExit(
            f"\n数据抓取失败（{last_err}）。\n"
            f"请检查网络后重跑，或把 {CSV_PATH.name} 手动放到：{BASE}\n"
        )

    # —— 增量检查：合并后整条重写，天然去重、补缺口 ——
    last_date_local = local[-1][0]
    try:
        recent = fetch_range((last_date_local - timedelta(days=10)).strftime("%Y-%m-%d"),
                             date.today().isoformat())
        merged = dict(local)
        merged.update(dict(recent))
        rows = sorted(merged.items())
        write_csv(rows)
        added = len([d for d in rows if d[0] > last_date_local])
        if added:
            print(f"数据更新：补 {added} 个交易日 → 共 {len(rows)} 行（截至 {rows[-1][0].date()}）")
        else:
            print(f"数据已是最新（{last_date_local.date()}，共 {len(rows)} 行）")
        return rows
    except Exception as e:  # noqa: BLE001
        print(f"[警告] 联网检查失败（{type(e).__name__}: {e}），改用本地数据，截至 {last_date_local.date()}")
        return local


def years(a, b):
    return (b - a).days / 365.25


def fit_quantile(xs, ys, q=BASE_Q):
    """一次项分位回归：返回 (截距 a, 斜率 b)，使残差 y − a − b·x 的 q 分位落在 0。

    给定斜率，最优截距就是残差的经验 q 分位；所以只对斜率做一维搜索——
    目标函数是凸的分段线性函数，黄金分割够用，不依赖 statsmodels。
    """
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


def fit_baseline(series):
    """series: [(date, value)] → 基线 (截距 a, 斜率 b)，x 以首日为原点（年）。"""
    t0 = series[0][0]
    return fit_quantile([years(t0, d) for d, _ in series],
                        [math.log(v) for _, v in series])


def main():
    data, live = fill_live(load())
    close = dict(data)
    t0 = data[0][0]
    last_date, last_close = data[-1]
    cur_tag = "｜盘中" if (live and live["intraday"]) else ""

    # 校验关键日期是否都在数据里（数据被截断时给出明确提示，而不是 KeyError）
    need = [dt.strptime(d, "%Y-%m-%d") for d, _ in TURNS]
    missing = [d.date().isoformat() for d in need if d not in close]
    if missing:
        raise SystemExit(f"数据缺少这些日期：{missing}\n请删除 {CSV_PATH} 后重跑，让它重新联网抓取。")

    turns = []
    for ds, kind in TURNS:
        d = dt.strptime(ds, "%Y-%m-%d")
        turns.append((d, close[d], kind))

    a, b = fit_baseline(data)
    ann = (math.exp(b) - 1) * 100

    def line_at(d):
        return math.exp(a + b * years(t0, d))

    line_today = line_at(last_date)
    gap = (last_close / line_today - 1) * 100
    drop_to_line = (line_today / last_close - 1) * 100

    # 距离基线（偏离）的历史百分位：逐日算 价格/基线−1，看当前值排在历史的第几百分位
    # 起点用样本首日（基线本身就是全样本 5% 分位，不挑点，也就没有「拟合起点」）
    pct_start = data[0][0]
    dev_hist = [(v / line_at(d) - 1) * 100 for d, v in data if d >= pct_start]
    pct_rank = 100.0 * sum(1 for x in dev_hist if x <= gap) / len(dev_hist)
    dev_min, dev_max = min(dev_hist), max(dev_hist)
    dev_med = sorted(dev_hist)[len(dev_hist) // 2]

    # 被套时间：价格原地不动，基线要涨多久才追上现价
    t_years = math.log(last_close / line_today) / b if last_close > line_today else 0.0
    catch_date = last_date + timedelta(days=int(round(t_years * 365.25)))
    catch_months = t_years * 12
    catch_price = line_at(catch_date)

    x_left = data[0][0] - timedelta(days=45)
    x_right = dt(2028, 12, 31)

    fig, ax = plt.subplots(figsize=(15, 8.4))
    fig.subplots_adjust(left=0.065, right=0.985, top=0.845, bottom=0.10)

    # 每个三角形下跌阶段的背景色（最后一轮颜色浅，表示未确认）
    for i in (1, 3, 5):
        ax.axvspan(turns[i][0], turns[i + 1][0], color=C_RED, alpha=0.05, zorder=0, lw=0)
    ax.axvspan(turns[7][0], turns[8][0], color=C_RED, alpha=0.03, zorder=0, lw=0)

    ax.plot([d for d, _ in data], [c for _, c in data], color=C_LINE, lw=1.1, zorder=3,
            label="国证价值100 收盘价")

    ax.plot([t[0] for t in turns], [t[1] for t in turns], color=C_ZIG, lw=1.15,
            ls=(0, (5, 3)), zorder=2.6, alpha=0.9)

    x_fit_l = max(x_left, dt(2012, 12, 31))
    ax.plot([x_fit_l, x_right], [line_at(x_fit_l), line_at(x_right)], color=C_FIT, lw=2.3,
            zorder=4, solid_capstyle="round",
            label=f"5% 分位基线（全样本分位回归，年化 +{ann:.1f}%）")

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
        ax.annotate(f"{d.date()}　{v:,.0f}\n↑ +{gain:.1f}%", xy=(d, v),
                    xytext=(0, 22), textcoords="offset points", fontsize=8.0, color=C_PEAK,
                    ha="center", va="bottom", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#cfcfcf", lw=0.7, alpha=0.96),
                    arrowprops=dict(arrowstyle="-", color="#bdbdbd", lw=0.6, shrinkA=0, shrinkB=3))

    # 底部：点位 + 跌幅
    bot_pos = {0: ((18, -16), "left"), 1: ((-18, -26), "right"), 2: ((-18, -28), "right"),
               3: ((-18, -28), "right"), 4: ((-18, -30), "right")}
    for j, idx in enumerate([0, 2, 4, 6, 8]):
        d, v, _ = turns[idx]
        if j == 0:
            txt = f"{d.date()}　{v:,.0f}\n首个低点（基期 1,000）"
        elif j == 4:
            loss = (v / turns[idx - 1][1] - 1) * 100
            txt = f"{d.date()}　{v:,.0f}\n↓ {loss:.1f}%（未确认）"
        else:
            loss = (v / turns[idx - 1][1] - 1) * 100
            txt = f"{d.date()}　{v:,.0f}\n↓ {loss:.1f}%"
        (dx, dy), ha = bot_pos[j]
        if j == 4:
            ax.annotate(txt, xy=(d, v), xytext=(dt(2026, 9, 1), 3700), textcoords="data",
                        fontsize=8.0, color=C_RED, ha="left", va="center", zorder=6,
                        linespacing=1.35,
                        bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#e8b4b4", lw=0.7, alpha=0.96),
                        arrowprops=dict(arrowstyle="-", color="#e0a0a0", lw=0.6, shrinkA=0, shrinkB=4))
            continue
        ax.annotate(txt, xy=(d, v), xytext=(dx, dy), textcoords="offset points",
                    fontsize=8.0, color=C_RED, ha=ha, va="top", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#e8b4b4", lw=0.7, alpha=0.96),
                    arrowprops=dict(arrowstyle="-", color="#e0a0a0", lw=0.6, shrinkA=0, shrinkB=4))

    # 每个三角形的时间跨度
    for i in range(4):
        d0, _, _ = turns[2 * i]
        d1, _, _ = turns[2 * i + 2]
        px, py = CYCLE_POS[i]
        ax.text(px, py, f"{d0.strftime('%Y-%m')} → {d1.strftime('%Y-%m')}　{years(d0, d1):.1f} 年",
                fontsize=7.9, color="#4a4a4a", ha="center", va="center", zorder=7,
                bbox=dict(boxstyle="round,pad=0.26", fc="#f7f9fc", ec="#cdd8e6", lw=0.7, alpha=0.95))

    # 当前点位
    ax.scatter([last_date], [last_close], s=42, facecolor="white", edgecolor="#6f6f6f",
               zorder=8, linewidth=1.4)
    ax.annotate(f"当前 {last_close:,.0f}（{last_date.date()}）{cur_tag}\n"
                f"较基线 {gap:+.1f}%｜历史 {pct_rank:.0f}% 分位\n"
                f"跌到基线还需 {drop_to_line:.1f}%\n"
                f"价格不动约 {catch_months:.0f} 个月追平（{catch_date.strftime('%Y-%m')}）",
                xy=(last_date, last_close), xytext=(dt(2026, 12, 20), 5400),
                textcoords="data", fontsize=8.0, color="#3a3a3a", ha="left", va="center", zorder=9,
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
    ax.text(0.60, 0.035,
            f"偏离分位（{pct_start.strftime('%Y-%m')} 起）：逐日算「价格/基线−1」，"
            f"当前 {gap:+.1f}% 排在 {pct_rank:.0f}% 分位\n"
            f"（历史区间 {dev_min:+.0f}% ~ {dev_max:+.0f}%，中位 {dev_med:+.0f}%）",
            transform=ax.transAxes, fontsize=7.6, color="#7a7a7a", ha="left", va="bottom",
            zorder=9, linespacing=1.4)

    ax.set_yscale("log")
    ax.set_ylim(700, 6200)
    ax.set_xlim(x_left, x_right)
    ax.yaxis.set_major_locator(FixedLocator([800, 1000, 1500, 2000, 3000, 4000, 5000]))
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
    ax.set_title("国证价值100指数（980081）：四个沿基线上行的三角形，第四个尚未确认",
                 fontsize=16, color="#1f4e79", fontweight="bold", loc="left", pad=40)
    live_note = "｜当日为盘中实时点位，收盘后以日线为准" if (live and live["intraday"]) else ""
    ax.text(0.0, 1.02,
            f"{data[0][0].date()} ~ {last_date.date()}｜底→顶→底 用虚线连接；"
            f"第四轮下跌进行中、低点未确认｜基线年化 +{ann:.1f}%{live_note}",
            transform=ax.transAxes, fontsize=9.0, color="#5a5a5a")
    ax.legend(loc="upper left", fontsize=8.9, frameon=True, framealpha=0.95,
              edgecolor="#cfcfcf", borderpad=0.7)

    fig.text(0.065, 0.024, "数据来源：国证指数网（cnindex.com.cn）官方日行情　·　"
                           "盘中顺延按腾讯行情 ETF 涨跌幅折算　·　绘图：Python / Matplotlib",
             fontsize=8.4, color="#7a7a7a")

    fig.savefig(PNG, facecolor="white")
    fig.savefig(PDF, facecolor="white")
    print(f"saved {PNG.name} / {PDF.name}")
    spot = "盘中" if (live and live["intraday"]) else ("ETF 折算收盘" if live else "日线收盘")
    print(f"基线年化 {ann:.2f}%｜当前 {last_close:.2f}（{last_date.date()} {spot}），"
          f"较基线 {gap:+.1f}%（历史 {pct_rank:.0f}% 分位），"
          f"跌到基线 {drop_to_line:.1f}%，价格不动 {catch_months:.0f} 个月追平（{catch_date.strftime('%Y-%m')}）")


if __name__ == "__main__":
    main()
