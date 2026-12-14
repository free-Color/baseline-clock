"""主文件：一屏看清各指数现在的"贵不贵、值不值得等"。

对每个指数（口径与各自 *_triangles.py / deanchor.py 完全一致）算四个读数：

    基线年化     全样本 5% 分位回归（对数直线）的斜率——不挑低点，直线定在
                 「历史上只有 5% 的交易日价格低于它」的位置（沪深300 为债锚本身的年化抬升速度）
    历史分位     当前「价格 / 基线 − 1」在过去全部交易日中的百分位，越低越便宜
    多久追上     价格原地不动，基线要涨多久才追上现价
    两年期望年化  假设两年内价格回到「历史 20% 分位」所在的位置：

                     exp = ((1 + 年化)^2 × (1 + 20%分位偏离) / (1 + 较基线))^(1/2) − 1

                 也就是 (1 + 年化) × √((1 + 分位偏离) / (1 + 较基线)) − 1。
                 分位偏离取历史「价格 / 基线 − 1」序列的 20% 分位点，越低越苛刻。
                 **例外**：当前分位 < 20% 时目标改为「当前分位」——此时价格已比
                 20% 分位更低，再拿 20% 分位当目标就是假设上涨，会算出虚高；改用
                 当前分位后期望年化≈基线年化。表格按这一列从高到低排序。

数据不重复抓取：直接复用各子脚本的 load() / fill_live()，因此联网更新、盘中顺延、
断网回退本地 CSV 的行为与单独运行子脚本一致；子脚本的画图、写 CSV 都不执行。
各指数的抓取函数用线程池并发执行（每个指数一个线程，各写自己的 CSV，没有共享状态），
总耗时约等于最慢的那一个，而不是五个相加。

运行：python main.py
输出：终端一张表 + 同目录 指数总表.csv（方便日后对比）

输出编码跟随下游：被重定向/接管道时用控制台代码页（PowerShell 5.1、PyCharm
运行窗口按它解码），DSH 会话里用 UTF-8；想强制指定就设 PYTHONIOENCODING。

注意：期望年化假设价格在两年内回到历史 20% 分位，是横向比较的刻度，不是收益预测。
"""
import csv
import importlib.util
import math
import os
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT_CSV = BASE / "指数总表.csv"
HORIZON = 2.0          # 期望年化的时间跨度（年）
TARGET_Q = 0.20        # 期望年化的目标位置：历史偏离序列的 20% 分位
CS300_HIST = BASE / "沪深300" / "hist_csi.csv"
CS300_K = 1.4437
CS300_START = "2005-01-04"


# ------------------------------------------------------------------ 工具
def _import(name, rel):
    """按文件路径导入子脚本；不会执行其 main()（各脚本都有 __main__ 守卫）。"""
    spec = importlib.util.spec_from_file_location(name, BASE / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # 让 dataclass/typing 之类能回头找模块
    spec.loader.exec_module(mod)
    return mod


def years(a, b):
    return (b - a).days / 365.25


def cagr(first, last, span_years):
    if first <= 0 or span_years <= 0:
        return 0.0
    return (last / first) ** (1.0 / span_years) - 1.0


def quantile(vals, q):
    """线性插值的分位数（vals 不必有序）。q 取 0~1。"""
    s = sorted(vals)
    if not s:
        return 0.0
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def expect_2y(ann, gap, target_dev):
    """两年内价格回到 target_dev 位置时的年化收益率（都是小数比率）。"""
    return ((1.0 + ann) ** HORIZON * (1.0 + target_dev) / (1.0 + gap)) ** (1.0 / HORIZON) - 1.0


def _clamp01(x):
    return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x


def score(r):
    """买入评级（0~100，分高 = 对现在买入有利）——收益和亏损是大头：

        收益 50  两年期望年化   ≤0% 得 0，≥15% 得 50，中间线性
        亏损 30  潜在最大亏损   0 得 30，≤−40% 得 0，中间线性
        便宜 20  历史分位       ≤10% 得 20，≥60% 得 0，中间线性

    基线年化不再单独计分（它已包含在两年期望年化里）；较基线、多久追上
    只展示，不参与评分。返回（收益分, 亏损分, 便宜分, 总分）。
    """
    s_ret = round(50.0 * _clamp01(r["expect"] / 0.15))
    s_loss = round(30.0 * _clamp01(1.0 + r["pot_loss"] / 0.40))
    s_pct = round(20.0 * _clamp01((0.60 - r["pct"] / 100.0) / 0.50))
    return s_ret, s_loss, s_pct, s_ret + s_loss + s_pct


# ------------------------------------------------------------------ 各指数
def analyze_triangle(mod, name, code, kind, scale, prec=0):
    """按子脚本自己的规则（拟合用哪些低点、分位从哪天起算）算读数。"""
    if kind == "cni":                       # 国证：load() 给 2 元组，自己再顺延
        data, live = mod.fill_live(mod.load())
        series = [(d, v) for d, v in data]
    elif kind == "fund":                    # 场外基金净值：load() 已是 [(date, nav)]，没有盘中顺延
        live = None
        series = [(d, v) for d, v in mod.load()]
    elif kind == "csi":                     # 中证指数：load() 已是 [(date, close)]，收盘后即有数据
        live = None
        series = [(d, v) for d, v in mod.load()]
    else:                                   # 标普：load() 已含 fill_live，返回 4 元组
        rows, live = mod.load()
        series = [(d, tr * scale) for d, _nav, _cum, tr in rows]

    t0 = series[0][0]
    last_date, last_close = series[-1]

    # 五个子脚本现在都是同一口径：全样本 5% 分位回归（不挑低点）
    a, b = mod.fit_baseline(series)
    pct_start = series[0][0]
    ann = math.exp(b) - 1.0

    def line_at(d):
        return math.exp(a + b * years(t0, d))

    line_today = line_at(last_date)
    gap = last_close / line_today - 1.0

    # 偏离序列与拟合/分位口径一致：模块若提供 _kept_series（国信价值剔除 2008-09
    # 跌到线下的点），就用剔除后的样本；其余指数用全样本。
    kept = mod._kept_series(series) if hasattr(mod, "_kept_series") else series
    dev_hist = [v / line_at(d) - 1.0 for d, v in kept if d >= pct_start]
    pct = 100.0 * sum(1 for x in dev_hist if x <= gap) / len(dev_hist)

    # 目标分位：正常取历史 20% 分位；当前已跌破 20%（更便宜）时改用当前分位，
    # 否则「两年回到 20% 分位」会变成上涨假设，期望年化虚高（改用后结果≈基线年化）。
    target_q = TARGET_Q if pct >= 20.0 else pct / 100.0
    target = quantile(dev_hist, target_q)

    # 潜在亏损：价格跌回历史最低偏离位置（价格/基线−1 的最小值），并把回撤
    # 期间基线还在涨的部分折进去（默认按一个月），得到从当前价起的最大亏损。
    dev_min = min(dev_hist)
    month_g = (1.0 + ann) ** (1.0 / 12.0) - 1.0
    pot_loss = (1.0 + dev_min) * (1.0 + month_g) / (1.0 + gap) - 1.0

    t_years = math.log(last_close / line_today) / b if last_close > line_today else 0.0

    return {
        "name": name, "code": code, "date": last_date.date(), "price": last_close,
        "ann": ann, "gap": gap, "pct": pct, "catch_years": t_years,
        "target": target,
        "expect": expect_2y(ann, gap, target),
        "dev_min": dev_min, "pot_loss": pot_loss,
        "live": live, "note": "", "prec": prec,
    }


def fetch_one(item):
    """抓取并计算一个指数。每个指数独立导入自己的子脚本、写自己的 CSV，
    彼此没有共享状态，所以可以丢进线程池并发跑。"""
    i, (name, code, rel, kind, scale, prec) = item
    mod = _import(f"_idx{i}", rel)
    return analyze_triangle(mod, name, code, kind, scale, prec)


def analyze_cs300():
    """沪深300 债锚：锚 = 1000 ×(债基/1000)^1.4437，年化取锚自身的抬升速度。"""
    mod = _import("deanchor", Path("沪深300") / "deanchor.py")
    rows = None
    if CS300_HIST.exists():
        cached = []
        with CS300_HIST.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                try:
                    cached.append((r["date"], float(r["tr"]), float(r["bond"])))
                except (ValueError, KeyError):
                    continue
        # 缓存够新（含周末，最多 4 个自然日）就不再联网；否则重抓，失败了才回退
        if cached and (date.today() - date.fromisoformat(cached[-1][0])).days <= 4:
            rows = cached
    if rows is None:
        try:
            rows = mod.load_all()
            with CS300_HIST.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["date", "tr", "bond"])
                w.writerows((d, f"{t:.4f}", f"{b:.4f}") for d, t, b in rows)
        except Exception as e:                                   # noqa: BLE001
            if not CS300_HIST.exists():
                raise SystemExit(f"沪深300 取数失败且无本地缓存：{e}") from e
            print(f"[警告] 中证接口失败（{type(e).__name__}），改用本地 hist_csi.csv")
            with CS300_HIST.open(encoding="utf-8-sig") as f:
                rows = [(r["date"], float(r["tr"]), float(r["bond"])) for r in csv.DictReader(f)]

    base = next((r for r in rows if r[0] >= CS300_START), rows[0])
    tr0, bd0 = base[1], base[2]
    norm = [(datetime.strptime(d, "%Y-%m-%d"), t / tr0 * 1000.0, b / bd0 * 1000.0)
            for d, t, b in rows]
    anchor = [(d, 1000.0 * (b / 1000.0) ** CS300_K) for d, _, b in norm]

    d_last, trn = norm[-1][0], norm[-1][1]
    anc = anchor[-1][1]
    ann = cagr(1000.0, anc, years(norm[0][0], d_last))
    gap = trn / anc - 1.0

    dev_hist = [t / a - 1.0 for (_, t, _), (_, a) in zip(norm, anchor)]
    pct = 100.0 * sum(1 for x in dev_hist if x <= gap) / len(dev_hist)

    t_years = math.log(1.0 + gap) / math.log(1.0 + ann) if gap > 0 else 0.0

    target_q = TARGET_Q if pct >= 20.0 else pct / 100.0
    target = quantile(dev_hist, target_q)

    dev_min = min(dev_hist)
    month_g = (1.0 + ann) ** (1.0 / 12.0) - 1.0
    pot_loss = (1.0 + dev_min) * (1.0 + month_g) / (1.0 + gap) - 1.0

    return {
        "name": "沪深300（债锚）", "code": "H00300", "date": d_last.date(), "price": trn,
        "ann": ann, "gap": gap, "pct": pct, "catch_years": t_years,
        "target": target,
        "expect": expect_2y(ann, gap, target),
        "dev_min": dev_min, "pot_loss": pot_loss,
        "live": None, "note": "锚=1000×(债基/1000)^1.4437", "prec": 0,
    }


# ------------------------------------------------------------------ 表格
def _w(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _pad(s, width, right=False):
    space = " " * max(0, width - _w(s))
    return space + s if right else s + space


def fmt_catch(r):
    if r["gap"] <= 0:
        return "已跌破基线"
    months = r["catch_years"] * 12
    when = r["date"] + timedelta(days=int(round(r["catch_years"] * 365.25)))
    if months < 1:
        return "不到 1 个月"
    return f"{months:.0f} 个月（{when.strftime('%Y-%m')}）"


# ------------------------------------------------------------------ 输出编码
def output_encoding():
    """挑一个与下游解码方式一致的编码，避免中文被按错的代码页解释成乱码。

    Windows 上 Python 的输出一旦被重定向/接进管道，默认按系统代码页（这台机器
    cp936）编码，而 PowerShell 5.1、PyCharm 的运行窗口也按同一个代码页解码，
    两边一致就不会乱码；但 DSH 的工具输出按 UTF-8 解码，所以要区别对待。
    优先级：PYTHONIOENCODING 等环境变量（调用方说了算）> 真终端 > DSH 会话
    > Windows 控制台代码页 > UTF-8。
    """
    if os.environ.get("PYTHONIOENCODING") or os.environ.get("PYTHONUTF8"):
        return None                                   # 调用方已指定编码，沿用
    if sys.stdout is None or sys.stdout.isatty():
        return None                                   # 真终端：走 Unicode 控制台通道
    if os.name != "nt" or os.environ.get("DSH_SHELL"):
        return "utf-8"
    try:
        import ctypes
        cp = int(ctypes.windll.kernel32.GetConsoleOutputCP())
    except Exception:                                 # noqa: BLE001
        return "utf-8"
    return "utf-8" if cp in (0, 65001) else f"cp{cp}"


def main():
    enc = output_encoding()
    for stream in (sys.stdout, sys.stderr):
        try:
            if enc:
                stream.reconfigure(encoding=enc, errors="replace")
            else:
                stream.reconfigure(errors="replace")
        except Exception:                             # noqa: BLE001
            pass

    specs = [
        ("国证价值100", "980081", Path("价值100") / "value100_triangles.py", "cni", 1.0, 0),
        ("国证成长100", "980080", Path("成长100") / "growth100_triangles.py", "cni", 1.0, 0),
        ("标普大盘红利", "SPCLLHCP", Path("标普大盘红利") / "spc50_triangles.py", "tr", 1000.0, 0),
        ("标普红利机会", "SPCSCDVP", Path("标普红利机会") / "spdiv_triangles.py", "tr", 1000.0, 0),
        # 场外基金：净值本身就是价格，不放大；小数位给 3 位（1.0000 起，现在 2.904）
        ("标普全球医疗", "000369", Path("标普全球医疗") / "spmed_triangles.py", "fund", 1.0, 3),
        # 中证指数：H21052 是 931052（国信价值）的全收益版本，含股息再投
        ("中证国信价值", "H21052", Path("国信价值") / "guosen_value.py", "cni", 1.0, 0),
    ]

    # 各指数并行抓取：I/O 密集，线程直接重叠网络等待时间
    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        results = list(pool.map(fetch_one, enumerate(specs)))

    # 按两年期望年化降序；分位<20% 的已在 analyze 里把目标分位改成当前分位（≈基线年化）
    results.sort(key=lambda r: r["expect"], reverse=True)

    head = ["指数", "代码", "数据截至\t", "现价\t\t", "基线年化\t", "较基线\t", "历史分位\t",
            "多久追上", "两年期望年化", "潜在最大亏损", "买入评级"]
    rows = []
    for r in results:
        s_ret, s_loss, s_pct, total = score(r)
        rows.append([
            r["name"], r["code"], r["date"].isoformat(), f"{r['price']:,.{r['prec']}f}",
            f"{r['ann']:+.1%}", f"{r['gap']:+.1%}", f"{r['pct']:.0f}%",
            fmt_catch(r), f"{r['expect']:+.1%}", f"{r['pot_loss']:+.1%}",
            f"{total}（收{s_ret}/亏{s_loss}/便{s_pct}）",
        ])

    widths = [max(_w(h), *(_w(row[i]) for row in rows)) for i, h in enumerate(head)]
    left = {0, 1, 2, 7}
    line = "─" * (sum(w + 2 for w in widths) + 1)

    print()
    print(f"  {len(results)} 个指数一览（截至 {max(r['date'] for r in results)}）")
    print(line)
    print(_pad("", 1) + "  ".join(
        _pad(h, widths[i], right=i not in left) for i, h in enumerate(head)))
    print(line)
    for row in rows:
        print(_pad("", 1) + "  ".join(
            _pad(v, widths[i], right=i not in left) for i, v in enumerate(row)))
    print(line)
    print("  分位越低越便宜（偏离历史区间的相对位置）；基线口径为「5% 分位回归」——直线定在")
    print("  「历史上只有 5% 的交易日低于它」的位置，不挑低点。国信价值额外剔除了 2008-09")
    print("  跌到线下那 139 天（否则 2008 年 -70% 的坑会把整条线拽低），其余指数仍是全样本。")
    print("  两年期望年化 = (1+年化)×√((1+20%分位偏离)/(1+较基线)) − 1，即「假设两年内回到历史 20% 分位」；")
    print("  分位<20% 时目标改用当前分位（价格已比 20% 分位更低，否则会算出虚高），结果≈基线年化；")
    print("  「多久追上」仍按回到基线算（追平 ≤ 2 年 ⇔ 回到基线的期望年化 ≥ 0）。沪深300 的基线是债锚，年化取锚抬升速度。")
    print("  潜在亏损 = 跌回历史最低偏离（价格/基线−1 的最小值）、并计入回撤期间基线一个月涨幅后的亏损幅度。")
    print("  买入评级（0~100）= 收益 50（两年期望年化 ≤0%→0、≥15%→50，线性）"
          "+ 亏损 30（潜在最大亏损 0→30、≤−40%→0，线性）"
          "+ 便宜 20（历史分位 ≤10%→20、≥60%→0，线性）；括号内是三项分解。")
    print("  基线年化不单独计分（已在两年期望年化里）；较基线、多久追上只展示，不重复计权。")

    live_note = [f"{r['name']}：盘中/成交价顺延" for r in results if r["live"]]
    if live_note:
        print("  " + "；".join(live_note) + "  ← 收盘后以日线/净值为准")

    with OUT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["date", "name", "code", "price", "baseline_ann", "vs_baseline",
                    "percentile", "catch_years", "expect_2y", "potential_loss",
                    "score_return", "score_loss", "score_pct", "score_total"])
        for r in results:
            s_ret, s_loss, s_pct, total = score(r)
            w.writerow([r["date"], r["name"], r["code"], f"{r['price']:.2f}",
                        f"{r['ann']:.6f}", f"{r['gap']:.6f}", f"{r['pct']:.1f}",
                        f"{r['catch_years']:.4f}", f"{r['expect']:.6f}", f"{r['pot_loss']:.6f}",
                        f"{s_ret}", f"{s_loss}", f"{s_pct}", f"{total}"])
    print(f"\n已写入 {OUT_CSV.name}")


if __name__ == "__main__":
    main()
