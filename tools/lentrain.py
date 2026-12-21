"""用历史结算截图训练「长度」数字模板（`mjd/digit_bank.npz`）。

截图来自 `shots/dialogs/`（遛鱼脚本每次弹结算窗都会自动存一张）。
`d000~d035` 这 36 张的长度已经人工读过，写在下面的 TRUTH 里；以后再攒到
新截图，只要把它加进 `shots/dialogs/labels.json`（{文件名: 长度}）就能一起训练。

用法:
    python tools/lentrain.py            # 训练 + 自检（把每张都重新认一遍）
    python tools/lentrain.py --show     # 顺便打印每张的切字结果
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mjd import length  # noqa: E402
from tools.fishdbg import load  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DIA = ROOT / "shots" / "dialogs"

# 人工读出来的 d000~d035（顺序即文件序号）
TRUTH = """62 5.3 76.6 61.4 31.2 3.4 12.4 14.1 61.9 32.8 62.5 18.9 32.6 7
5.4 45.2 5.1 41 63 60.6 45.8 2.8 31.4 50.3 34.7 31.4 59.5 32.9 35.8 61.4 30
35.6 102.5 59 5.4 3.7""".split()


def labels() -> dict[str, str]:
    """文件名 → 长度。内置 d000~d035，再叠加 labels.json。"""
    out = {f"d{i:03d}.png": t for i, t in enumerate(TRUTH)}
    extra = DIA / "labels.json"
    if extra.exists():
        out.update(json.loads(extra.read_text(encoding="utf-8")))
    return out


def chars(img) -> list[np.ndarray]:
    """切出这一行的每个字（含前后缀，交给调用方对齐）。"""
    a = length.rgb_of(img)
    band = length.text_band(a)
    m = length.gold_mask(band)
    out = []
    for x0, x1 in length.col_runs(m):
        g = length.glyph(m, x0, x1)
        if g is not None:
            out.append(g)
    return out


# live 抓图会先把窗口画面缩放成标定尺寸（`win._to_capture_size`），窗口越小，
# 字被放大得越糊，模板只按原始尺寸训练时「8」会被认成「3」。所以训练时把每张
# 截图按若干典型窗口宽度重放一遍同样的缩放，把退化字形也收进模板库。
AUG_WIDTHS = (420, 460, 520, 552, 620, 700, 800, 1000, 1200)
BALANCE_PER_CLASS = 16     # 每类最多留多少个模板（等量抽稀，避免类别票数失衡）


def _simulate(img, width: int):
    """按 `win.grab_window` 的方式把画面缩放成标定尺寸。"""
    h = int(round(width * length.CALIB_H / length.CALIB_W))
    small = cv2.resize(img, (width, h), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (length.CALIB_W, length.CALIB_H),
                      interpolation=cv2.INTER_LINEAR)


def _iou_dist(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a > 0, b > 0
    return 1.0 - float(np.logical_and(a, b).sum()) / max(
        float(np.logical_or(a, b).sum()), 1.0)


def _balance(bank: dict[str, list[np.ndarray]], k: int = BALANCE_PER_CLASS):
    """每类最多留 k 个模板（最远点采样）。

    最近邻取的是全库最小值，模板多的类天然更容易赢，所以按类等量抽稀，
    每类留 k 个互相最不相同的代表字形。
    """
    out: dict[str, list[np.ndarray]] = {}
    for ch, arrs in bank.items():
        if len(arrs) <= k:
            out[ch] = list(arrs)
            continue
        picked = [arrs[0]]
        while len(picked) < k:
            best_i, best_d = None, -1.0
            for i, a in enumerate(arrs):
                d = min(_iou_dist(a, p) for p in picked)
                if d > best_d:
                    best_i, best_d = i, d
            picked.append(arrs[best_i])
        out[ch] = picked
    return out


def build(show: bool = False) -> dict[str, np.ndarray]:
    lab = labels()
    bank: dict[str, list[np.ndarray]] = defaultdict(list)
    skipped = []
    for fn, t in sorted(lab.items()):
        p = DIA / fn
        if not p.exists():
            continue
        base = length.rgb_of(load(p))
        want = ["长", "度", ":"] + list(t) + ["C", "M"]
        used = 0
        for width in AUG_WIDTHS:
            gs = chars(_simulate(base, width) if width != length.CALIB_W else base)
            if len(gs) != len(want):
                continue          # 该尺度下切字没对齐（小数点糊掉），跳过这一档
            used += 1
            for ch, g in zip(want, gs):
                bank[ch].append(g)
        if not used:
            gs = chars(base)
            skipped.append((fn, t, len(gs), len(want)))
    if show:
        for fn, t, n, w in skipped:
            print(f"  跳过 {fn} {t}CM：切出 {n} 段，期望 {w}")
    print("  模板数量(抽稀后):",
          {k: len(v) for k, v in sorted(_balance(bank).items())})
    arrs = {k: np.stack(v) for k, v in _balance(bank).items()}
    np.savez(length.BANK, **arrs)
    print(f"  已写入 {length.BANK.relative_to(ROOT)}（{sum(len(v) for v in arrs.values())} 个字形）")
    return arrs


def check(show: bool = False) -> int:
    lab = labels()
    bad = 0
    for fn, t in sorted(lab.items()):
        p = DIA / fn
        if not p.exists():
            continue
        v, text, dist = length.read_length_detail(load(p))
        ok = v is not None and abs(v - float(t)) < 0.051
        if not ok:
            bad += 1
            print(f"  !! {fn} 期望 {t} 实得 {v}  字串={text!r} 最差距离={dist:.1f}")
        elif show:
            print(f"  {fn} {text} -> {v}  (最差 {dist:.1f})")
    n = sum(1 for fn in lab if (DIA / fn).exists())
    print(f"  自检: {n - bad}/{n} 正确")
    return bad


def check_windows(show: bool = False) -> int:
    """按几种典型窗口宽度重放抓图，检查整条 live 链路读得准不准。

    窗口宽 552 是标定尺寸；更宽 → 抓图时缩小；更窄 → 放大（越放大越糊，
    「8」最容易认成「3」）。
    """
    lab = labels()
    total = bad = 0
    worst = []
    for width in (420, 460, 520, 552, 700, 1000, 1200):
        for fn, t in sorted(lab.items()):
            p = DIA / fn
            if not p.exists():
                continue
            total += 1
            img = _simulate(length.rgb_of(load(p)), width)
            v, text, _ = length.read_length_detail(img)
            if v is None or abs(v - float(t)) > 0.051:
                bad += 1
                worst.append((width, fn, t, v, text))
    rate = (total - bad) / max(total, 1)
    print(f"  多窗口自检: {total - bad}/{total} 正确 ({rate:.1%})")
    if show:
        for width, fn, t, v, text in worst[:20]:
            print(f"    w={width} {fn} 期望 {t} 实得 {v} 字串={text!r}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()
    build(show=a.show)
    # 训练完把缓存清掉，用新模板重新认
    length._bank_cache = None
    bad = check(show=a.show)
    bad += check_windows(show=a.show)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
