"""标普全球1200医疗保健 · 广发 000369 三角形周期图

数据说明：场外可买的是 **000369（广发全球医疗保健）**，这里直接用它的**累计净值**
（人民币计价、含分红再投、已扣管理费/托管费），序列从成立日 2013-12-10 起。
两个口径要说清：
  - 这是**持有人真实拿到的曲线**，不是指数本身，也不是美元价：汇率、QDII 费率、
    申赎磨损都在里面，所以形态与 IXJ 美元日线不完全同相（2018 年人民币贬值，
    把美股那轮下跌基本抹平，净值到 2018-12-03 反而创新高）。
  - 起点净值 1.0000 是成立日，序列最低点，作为第一个底。

画法与价值100 / 标普红利 / 标普大盘红利50 一致：对数坐标、大底基线、底→顶→底虚线三角形、
每轮下跌背景色，外加「偏离历史分位」与「追平时间」（价格不动、基线多久追上现价）。

基线口径（与那几个脚本不同）：不挑低点，直接取**全样本 5% 分位回归**的对数直线——
直线定在「历史上只有 5% 的交易日净值低于它」，底部自己贴着线走，省掉「哪几个低点算数」的取舍。
实算 6 低点最小二乘年化 +7.73%，5% 分位 +7.59%，两者几乎重合（旧口径下只有 2.8% 的交易日在线下）。

四个完整三角形，加第五轮上行（顶刚出现、未确认）：
  2013-12-10(1.00) → 2015-08-17(1.356) → 2016-02-15(1.175)
  2016-02-15(1.175) → 2018-12-03(1.662) → 2018-12-21(1.472)
  2018-12-21(1.472) → 2020-02-11(1.856) → 2020-03-23(1.436)
  2020-03-23(1.436) → 2022-11-30(2.345) → 2023-03-15(2.111)
  2023-03-15(2.111) → 2026-11-04(2.943)

依赖：matplotlib。数据：同目录 spmed_000369.csv（缺失自动联网抓取）。
运行：python spmed_triangles.py
输出：同目录 标普全球医疗_三角形周期.png / .pdf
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
CSV_PATH = BASE / "spmed_000369.csv"
PNG = BASE / "标普全球医疗_三角形周期.png"
PDF = BASE / "标普全球医疗_三角形周期.pdf"

plt.rcParams.update({
    "font.sans-serif": ["Microsoft YaHei", "SimHei"],
    "font.family": "sans-serif",
    "axes.unicode_minus": False,
    "figure.dpi": 110,
    "savefig.dpi": 200,
})

# 底/顶交替；最后一顶（2026-11-04）刚出现，尚未确认
TURNS = [("2013-12-10", "low"), ("2015-08-17", "high"), ("2016-02-15", "low"),
         ("2018-12-03", "high"), ("2018-12-21", "low"), ("2020-02-11", "high"),
         ("2020-03-23", "low"), ("2022-11-30", "high"), ("2023-03-15", "low"),
         ("2026-11-04", "high")]

# 基线的口径：全样本「5% 分位回归」的对数直线。
# 旧做法是手挑 6 个回撤低点做最小二乘；现在不挑点——直线定在「历史上只有 5% 的
# 交易日净值低于它」的位置，底部自己贴着线走。低点选谁不选谁不再改变结论。
BASE_Q = 0.05

# 夹在第五轮里的中级回撤（只上背景色，不算三角形一角）
MID_DROP = "2025-05-14"

# 每轮下跌阶段（背景色）：三角形的高→下一个低；最后一组是夹在末段里的中级回撤
DROPS = [("2015-08-17", "2016-02-15"), ("2018-12-03", "2018-12-21"),
         ("2020-02-11", "2020-03-23"), ("2022-11-30", "2023-03-15"),
         ("2024-08-30", "2025-05-14")]

C_LINE = "#2f5d8a"
C_RED = "#c00000"
C_FIT = "#8b0000"
C_PEAK = "#4d4d4d"
C_ZIG = "#8f98a3"
C_GRID = "#d9d9d9"
C_TXT = "#3a3a3a"

# 三角形时间跨度标签的位置（数据坐标：(日期, 净值)），放在三角形内部上方的空白处
CYCLE_POS = [(dt(2014, 9, 1), 1.44), (dt(2017, 5, 1), 1.78),
             (dt(2019, 7, 1), 2.02), (dt(2021, 3, 1), 2.32)]

# 顶部/底部标注的偏移（points）
TOP_OFF = {"2015-08-17": (0, 24), "2018-12-03": (0, 24), "2020-02-11": (-28, 26),
           "2022-11-30": (0, 26), "2026-11-04": (-10, 26)}
BOT_OFF = {"2016-02-15": (-16, -30, "right"),
           "2018-12-21": (-14, -46, "right"), "2020-03-23": (16, -30, "left"),
           "2023-03-15": (16, -30, "left")}

HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
NAV_URL = "https://stock.finance.sina.com.cn/fundInfo/api/openapi.php/CaihuiFundInfoService.getNav"
SYMBOL = "000369"


def fetch_page(page, num=100):
    """抓一页累计净值，返回 ([(date, nav)], total_num)。

    新浪接口按日期升序分页：page=1 是最早的 100 条，最后一页才是最新净值。
    """
    q = urllib.parse.urlencode({"symbol": SYMBOL, "datefrom": "2000-01-01",
                                "dateto": "2030-12-31", "page": page, "num": num})
    req = urllib.request.Request(NAV_URL + "?" + q, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read().decode("utf-8", "ignore"))["result"]["data"]
    rows = []
    for x in d["data"]:
        try:
            rows.append((dt.strptime(x["fbrq"][:10], "%Y-%m-%d"), float(x["ljjz"])))
        except (KeyError, ValueError, TypeError):
            continue
    return rows, int(d["total_num"])


def fetch_full():
    """抓 000369 全部累计净值，返回 [(date, nav)]，按日期升序。"""
    out, page = {}, 1
    while True:
        rows, total = fetch_page(page)
        for d, v in rows:
            out[d] = v
        if page * 100 >= total or not rows:
            break
        page += 1
        time.sleep(0.12)
    if len(out) < 500:
        raise ValueError(f"返回行数异常：{len(out)}")
    return sorted(out.items())


def fetch_latest_date():
    """只抓第 1 页（拿总数）和最后一页，返回远端最新日期。

    31 页全量要 31 次请求 + 每页 0.12s 睡眠；判断「本地够不够新」只需要 2 次。
    """
    rows1, total = fetch_page(1)
    last_page = (total + 99) // 100
    rows = rows1 if last_page <= 1 else fetch_page(last_page)[0]
    return max(d for d, _ in rows)


def read_csv():
    uniq = {}
    with CSV_PATH.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            try:
                uniq[dt.strptime(r["date"][:10], "%Y-%m-%d")] = float(r["nav"])
            except (ValueError, KeyError):
                continue
    return sorted(uniq.items())


def write_csv(rows):
    with CSV_PATH.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["date", "nav"])
        for d, c in rows:
            w.writerow([d.strftime("%Y-%m-%d"), f"{c:.4f}"])


def load():
    """读本目录 CSV 并补齐最新净值：

    - 文件缺失或行数太少  → 全量抓（重试 3 次）
    - 已有数据            → 先探远端最新日期（2 次请求）；本地已经最新就跳过全量，
                            否则再抓全量并合并（顺便修掉缺行/乱序）
    - 联网失败            → 只报警告，继续用本地数据（不会让脚本跑不起来）
    """
    local = read_csv() if CSV_PATH.exists() else []
    if local:
        try:
            if fetch_latest_date() <= local[-1][0]:
                print(f"数据已是最新（{local[-1][0].date()}，共 {len(local)} 行）")
                return local
        except Exception:  # noqa: BLE001
            pass            # 探针失败就走下面的全量逻辑，那里有重试和本地回退

    last_err = ""
    for i in range(3):
        try:
            remote = fetch_full()
            merged = dict(local)
            before = len(merged)
            merged.update(dict(remote))
            rows = sorted(merged.items())
            write_csv(rows)
            added = len(rows) - before
            if added == 0:
                print(f"数据已是最新（{rows[-1][0].date()}，共 {len(rows)} 行）")
            else:
                print(f"数据更新：新增 {added} 个净值日，共 {len(rows)} 行（截至 {rows[-1][0].date()}）")
            return rows
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(2 + i)

    if len(local) >= 500:
        print(f"⚠ 联网失败（{last_err}），用本地数据，截至 {local[-1][0].date()}")
        return local
    raise SystemExit(f"抓取失败（{last_err}）。请把 {CSV_PATH.name} 放到 {BASE}")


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
    data = load()
    close = dict(data)
    t0 = data[0][0]
    last_date, last_close = data[-1]

    need = [dt.strptime(d, "%Y-%m-%d") for d, _ in TURNS] + \
           [dt.strptime(MID_DROP, "%Y-%m-%d")]
    missing = [d.date().isoformat() for d in need if d not in close]
    if missing:
        raise SystemExit(f"数据缺少这些日期：{missing}\n请删除 {CSV_PATH} 后重跑，让它重新联网抓取。")

    turns = [(dt.strptime(ds, "%Y-%m-%d"), close[dt.strptime(ds, "%Y-%m-%d")], k)
             for ds, k in TURNS]

    a, b = fit_baseline(data)
    ann = (math.exp(b) - 1) * 100

    def line_at(d):
        return math.exp(a + b * years(t0, d))

    line_today = line_at(last_date)
    gap = (last_close / line_today - 1) * 100
    need_pct = (line_today / last_close - 1) * 100

    # 偏离分位：逐日算「净值/基线−1」，从第一天起算（基线本身就是全样本 5% 分位）
    pct_start = data[0][0]
    dev_hist = [(v / line_at(d) - 1) * 100 for d, v in data if d >= pct_start]
    pct_rank = 100.0 * sum(1 for x in dev_hist if x <= gap) / len(dev_hist)
    below = 100.0 * sum(1 for x in dev_hist if x < 0) / len(dev_hist)
    dev_min, dev_max = min(dev_hist), max(dev_hist)
    dev_med = sorted(dev_hist)[len(dev_hist) // 2]

    # 追平时间：净值原地不动，基线要涨多久才追上现价
    t_years = math.log(last_close / line_today) / b if last_close > line_today else 0.0
    catch_date = last_date + timedelta(days=int(round(t_years * 365.25)))
    catch_months = t_years * 12
    catch_price = line_at(catch_date)

    x_left = data[0][0] - timedelta(days=60)
    x_right = dt(2029, 6, 30)

    fig, ax = plt.subplots(figsize=(15, 8.4))
    fig.subplots_adjust(left=0.065, right=0.975, top=0.845, bottom=0.10)

    for i, (p, t) in enumerate(DROPS):
        ax.axvspan(dt.strptime(p, "%Y-%m-%d"), dt.strptime(t, "%Y-%m-%d"),
                   color=C_RED, alpha=0.05 if i < 4 else 0.03, zorder=0, lw=0)

    ax.plot([d for d, _ in data], [c for _, c in data], color=C_LINE, lw=1.2, zorder=3,
            label="000369 累计净值（广发全球医疗保健，人民币）")

    ax.plot([t[0] for t in turns], [t[1] for t in turns], color=C_ZIG, lw=1.15,
            ls=(0, (5, 3)), zorder=2.6, alpha=0.9)

    x_fit_l = dt(2013, 10, 1)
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
        dx, dy = TOP_OFF.get(d.strftime("%Y-%m-%d"), (0, 24))
        tail = "（未确认）" if i == len(turns) - 1 else ""
        ax.annotate(f"{d.date()}　{v:,.3f}\n↑ +{gain:.1f}%{tail}", xy=(d, v),
                    xytext=(dx, dy), textcoords="offset points", fontsize=8.0, color=C_PEAK,
                    ha="center", va="bottom", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#cfcfcf", lw=0.7, alpha=0.96),
                    arrowprops=dict(arrowstyle="-", color="#bdbdbd", lw=0.6, shrinkA=0, shrinkB=3))

    # 底部：点位 + 跌幅
    for i, (d, v, kind) in enumerate(turns):
        if kind != "low":
            continue
        loss = (v / turns[i - 1][1] - 1) * 100
        if i == 0:
            # 起点贴左边界，标注框会和年份刻度打架，改在副标题里说明
            continue
        if d.strftime("%Y-%m-%d") == "2020-03-23":
            txt = f"{d.date()}　{v:,.3f}\n↓ {loss:.1f}%（疫情底）"
        else:
            txt = f"{d.date()}　{v:,.3f}\n↓ {loss:.1f}%"
        dx, dy, ha = BOT_OFF.get(d.strftime("%Y-%m-%d"), (0, -28, "center"))
        ax.annotate(txt, xy=(d, v), xytext=(dx, dy), textcoords="offset points",
                    fontsize=7.9, color=C_RED, ha=ha, va="top", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#e8b4b4", lw=0.7, alpha=0.96),
                    arrowprops=dict(arrowstyle="-", color="#e0a0a0", lw=0.6, shrinkA=0, shrinkB=4))

    # 每个三角形的时间跨度（顶/底交替，取两个低点之间）
    lows = [t for t in turns if t[2] == "low"]
    for i in range(len(lows) - 1):
        d0, d1 = lows[i][0], lows[i + 1][0]
        px, py = CYCLE_POS[i]
        ax.text(px, py, f"{d0.strftime('%Y-%m')} → {d1.strftime('%Y-%m')}　{years(d0, d1):.1f} 年",
                fontsize=7.8, color="#4a4a4a", ha="center", va="center", zorder=7,
                bbox=dict(boxstyle="round,pad=0.26", fc="#f7f9fc", ec="#cdd8e6", lw=0.7, alpha=0.95))

    # 夹在第五轮里的中级回撤（只上背景色，不算三角形一角）
    d_mid = dt.strptime(MID_DROP, "%Y-%m-%d")
    if d_mid in close:
        lvl = close[d_mid]
        ax.annotate(f"{MID_DROP}　{lvl:,.3f}\n↓ {(lvl / close[dt(2024, 8, 30)] - 1) * 100:.1f}%（中级回撤）",
                    xy=(d_mid, lvl), xytext=(26, -66), textcoords="offset points",
                    fontsize=7.6, color="#6f6f6f", ha="left", va="top", zorder=6, linespacing=1.35,
                    bbox=dict(boxstyle="round,pad=0.26", fc="white", ec="#d0d0d0", lw=0.7, alpha=0.95),
                    arrowprops=dict(arrowstyle="-", color="#c9c9c9", lw=0.6, shrinkA=0, shrinkB=4))

    # 当前点位
    ax.scatter([last_date], [last_close], s=42, facecolor="white", edgecolor="#6f6f6f",
               zorder=8, linewidth=1.4)

    # 追平时间：从现价画一条水平虚线到基线追平的位置
    ax.plot([last_date, catch_date], [last_close, last_close], color="#9aa0a6", lw=1.0,
            ls=(0, (2, 3)), zorder=6)
    ax.scatter([catch_date], [catch_price], s=46, marker="D", facecolor="white",
               edgecolor=C_FIT, linewidth=1.4, zorder=8)
    ax.text(catch_date + timedelta(days=20), catch_price * 0.972,
            f"基线追平 {catch_date.strftime('%Y-%m')}", fontsize=7.6, color=C_FIT,
            ha="left", va="top", zorder=9)

    # 偏离分位 + 当前位置的说明（右下角空白处）
    ax.text(0.47, 0.035,
            f"当前 {last_close:,.3f}（{last_date.date()}）：较基线 {gap:+.1f}%，跌到基线 {abs(need_pct):.1f}%，"
            f"净值不动约 {catch_months:.0f} 个月被基线追上（{catch_date.strftime('%Y-%m')}）\n"
            f"基线 = 全样本 5% 分位回归线：历史上 {below:.0f}% 的交易日净值低于它\n"
            f"偏离分位（{pct_start.strftime('%Y-%m')} 起逐日算「净值/基线−1」）："
            f"当前 {gap:+.1f}% 排在 {pct_rank:.0f}% 分位\n"
            f"（历史区间 {dev_min:+.0f}% ~ {dev_max:+.0f}%，中位 {dev_med:+.0f}%）",
            transform=ax.transAxes, fontsize=7.6, color="#7a7a7a", ha="left", va="bottom",
            zorder=9, linespacing=1.4)

    ax.set_yscale("log")
    ax.set_ylim(0.93, 3.45)
    ax.set_xlim(x_left, x_right)
    ax.yaxis.set_major_locator(FixedLocator([1.0, 1.2, 1.5, 2.0, 2.5, 3.0]))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, p: f"{v:,.1f}"))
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

    ax.set_ylabel("000369 累计净值（人民币，对数坐标）", fontsize=10.5, color=C_TXT, labelpad=10)
    ax.set_title("标普全球1200医疗保健（广发 000369）：沿基线上行的四个三角形，第五轮还在走",
                 fontsize=16, color="#1f4e79", fontweight="bold", loc="left", pad=40)
    ax.text(0.0, 1.02,
            f"{data[0][0].date()} 成立（净值 1.0000）~ {last_date.date()}｜000369 累计净值（人民币、含分红再投）｜"
            f"底→顶→底 虚线连接｜基线年化 +{ann:.1f}%",
            transform=ax.transAxes, fontsize=9.0, color="#5a5a5a")
    ax.legend(loc="upper left", fontsize=8.9, frameon=True, framealpha=0.95,
              edgecolor="#cfcfcf", borderpad=0.7)

    fig.text(0.065, 0.026,
             "数据来源：新浪财经 基金净值（000369 广发全球医疗保健，累计净值、人民币、含分红再投）"
             "　·　绘图：Python / Matplotlib",
             fontsize=8.4, color="#7a7a7a")
    fig.text(0.065, 0.006,
             "注：2018 年那轮美股 1 月见顶，人民币贬值把净值顶部推到 12 月，在净值上只回撤 18 天（-11.4%）——"
             "这是人民币计价与美元价格的口径差，不是数据错。",
             fontsize=8.0, color="#8a8a8a")

    fig.savefig(PNG, facecolor="white")
    fig.savefig(PDF, facecolor="white")
    print(f"saved {PNG.name} / {PDF.name}")
    print(f"基线年化 {ann:.2f}%｜当前 {last_close:.3f}，较基线 {gap:+.1f}%（历史 {pct_rank:.0f}% 分位），"
          f"跌到基线 {abs(need_pct):.1f}%，净值不动 {catch_months:.0f} 个月追平（{catch_date.strftime('%Y-%m')}）")


if __name__ == "__main__":
    main()
