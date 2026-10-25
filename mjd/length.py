"""从「恭喜获得」结算弹窗里读鱼的长度，并找到「原价出售」按钮。

为什么要自己认字
----------------
* 弹窗里那一行 `长度:62.8CM` 是固定点阵的金色小字，只有数字、`.`、`C`、`M`
  这些字形，而机器上又没装 OCR（tesseract / easyocr 都没有）。
* 所以按「切字 → 模板最近邻」来做：字高固定 ≈20px、字距固定、
  位置随文本居中而平移，而「C」「M」永远在行尾。
* 数字的**结构**比单个字的形状更可靠：这一行的语法固定为
  `长度:整数[.小数]CM`，而「冒号」和「小数点」在这一号字下长得几乎一样
  （都只是一小撮墨点，模板差异只有 5 个像素）。所以不用正则猜，
  而是按位置解析：
    1. 先找到行尾那对 `C` `M`（从右往左找，行尾后面多切出来的光晕杂字自动丢掉）；
    2. 从 `M` 往前收数字，遇到的第一个「墨点」（墨量 ≤ `DOT_MAX_AREA`）就是小数点；
    3. 「长度:」里的冒号也是墨点，但它前面没有数字，所以不会被当成小数点。
  这样即使冒号/小数点认错（两者模板距离只有 0.01），读数也不会错。
* 模板由 36 张历史弹窗截图（`shots/dialogs/d000~d035`）训练，
  留一验证见 `tools/lentrain.py`。字形匹配用 1−IoU（只看墨迹重合度），
  比「全画布平均绝对差」灵敏得多——后者会被 90% 的空白稀释。

按钮定位
--------
「原价出售」是青绿色圆角按钮。颜色 (57,158,123) 很独特，
而橙色「前往鱼塘」、鱼身、金色文字都进不了这个阈值。
新纪录时会出现两个按钮，出售键在左边——取最左边的那个就对了。
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

# 文字带：y 488~522 覆盖那一行字（行高 20，上下留余量）
BAND_Y0, BAND_Y1 = 488, 522
# x 放到 165：三位整数 + 一位小数（`102.5`）时整行最长，最左会到 210 附近
BAND_X0, BAND_X1 = 165, 390
MIN_COL_W = 2          # 列投影里至少这么宽的段才算一个字（滤掉噪点）
CW, CH = 16, 26        # 单字模板画布（宽, 高）

BANK = Path(__file__).with_name("digit_bank.npz")

# 墨量 ≤ 这个值的算「墨点」：小数点、冒号。数字最少也有 ~40 个墨点。
DOT_MAX_AREA = 20
# 单字 1−IoU 距离上限：同字 ≈0，异字 ≥0.25。超过就认为这一帧还没画全。
MAX_GLYPH_DIST = 0.42

# 「原价出售」按钮所在的横带（弹窗中部偏下）
SELL_BAND = (548, 636)
SELL_MIN_AREA = 2200
SELL_MIN_W, SELL_MIN_H = 70, 22


def rgb_of(img) -> np.ndarray:
    """PIL / ndarray 都接。"""
    if isinstance(img, np.ndarray):
        return img if img.ndim == 3 else np.stack([img] * 3, -1)
    return np.asarray(img.convert("RGB"))


def gold_mask(a: np.ndarray) -> np.ndarray:
    """金色小字（长度那一行）。"""
    r = a[..., 0].astype(np.int16)
    g = a[..., 1].astype(np.int16)
    b = a[..., 2].astype(np.int16)
    return ((r > 190) & (g > 130) & (b < 140) & (r - b > 55)).astype(np.uint8)


def col_runs(m: np.ndarray, min_w: int = MIN_COL_W) -> list[tuple[int, int]]:
    """按列投影切字，返回 [(x0, x1), ...]。"""
    cols = (m.sum(0) > 0).astype(np.int8)
    out: list[tuple[int, int]] = []
    cur = None
    for i, v in enumerate(cols):
        if v and cur is None:
            cur = i
        elif not v and cur is not None:
            if i - cur >= min_w:
                out.append((cur, i))
            cur = None
    if cur is not None and len(cols) - cur >= min_w:
        out.append((cur, len(cols)))
    return out


def glyph(m: np.ndarray, x0: int, x1: int) -> np.ndarray | None:
    """把一个字放进 CW×CH 画布，保留它在行内的上下位置（底对齐）。"""
    sub = m[:, x0:x1]
    ys = np.nonzero(sub.sum(1))[0]
    if not len(ys):
        return None
    y0, y1 = int(ys[0]), int(ys[-1]) + 1
    sub = sub[y0:y1]
    canvas = np.zeros((CH, CW), np.uint8)
    h = min(sub.shape[0], CH - min(y0, CH - 1))
    w = min(sub.shape[1], CW)
    if h <= 0 or w <= 0:
        return None
    canvas[y0:y0 + h, :w] = sub[:h, :w]
    return canvas


_bank_cache: dict | None = None


def load_bank(path: Path = BANK) -> dict[str, np.ndarray]:
    global _bank_cache
    if _bank_cache is None:
        d = np.load(path)
        _bank_cache = {k: d[k] for k in d.files}
    return _bank_cache


def classify(c: np.ndarray, bank: dict[str, np.ndarray]) -> tuple[str, float]:
    """最近邻，距离 = 1 − IoU（只看墨迹重合，不受大片空白稀释）。

    同字 ≈0.0，异字一般 ≥0.25；冒号 vs 小数点这种只差 5 个像素的字
    也能拉开到 0.3 以上（旧的平均绝对差只有 0.01，几乎分不开）。
    """
    best_l, best_d = "", 1e9
    cc = c > 0
    n_cc = int(cc.sum())
    for k, arr in bank.items():
        a = arr > 0
        inter = np.logical_and(a, cc).sum(axis=(1, 2)).astype(np.float32)
        union = (np.logical_or(a, cc).sum(axis=(1, 2))).astype(np.float32)
        d = 1.0 - inter / np.maximum(union, 1.0)
        i = int(d.argmin())
        if float(d[i]) < best_d:
            best_l, best_d = k, float(d[i])
    return best_l, best_d


def split_glyphs(m: np.ndarray) -> list[tuple[np.ndarray, int]]:
    """按列投影切字，返回 [(字形画布, 墨量), ...]。"""
    out: list[tuple[np.ndarray, int]] = []
    for x0, x1 in col_runs(m):
        g = glyph(m, x0, x1)
        if g is not None:
            out.append((g, int(g.sum())))
    return out


DIGITS = set("0123456789")
# 「长度」两个字和冒号可能被文字带左边界切掉一部分，认成什么都不该紧挨在数字左边；
# 这里列出可以安全忽略的前缀字。
PREFIX_OK = {"长", "度", ":", ".", ""}


def parse_glyphs(items: list[tuple[np.ndarray, int]],
                 bank: dict[str, np.ndarray]) -> tuple[float | None, str, float]:
    """按 `长度:整数[.小数]CM` 的结构解析切好的字形。

    返回 (值, 认出来的字串, 最差单字距离)；结构不完整就返回 (None, 字串, 距离)。
    """
    labels: list[str] = []
    dists: list[float] = []
    for g, area in items:
        if area <= DOT_MAX_AREA:
            # 墨点：小数点 / 冒号 / 行尾光晕碎点，靠位置判断，不靠模板
            labels.append(".")
            dists.append(0.0)
        else:
            lab, d = classify(g, bank)
            labels.append(lab)
            dists.append(d)
    text = "".join(labels)

    # 1. 从右往左找行尾的 C、M（行尾后面还可能有光晕切出来的碎点，直接忽略）
    cm = None
    for i in range(len(items) - 2, -1, -1):
        if labels[i] == "C" and labels[i + 1] == "M" \
                and dists[i] <= MAX_GLYPH_DIST and dists[i + 1] <= MAX_GLYPH_DIST:
            cm = i
            break
    if cm is None:
        return None, text, max(dists or [99.0])

    # 2. 从 M 往前收数字；碰到第一个墨点就当小数点（它前面还有数字才算）
    i = cm - 1
    frac: list[str] = []
    while i >= 0 and labels[i] in DIGITS and items[i][1] > DOT_MAX_AREA:
        frac.insert(0, labels[i])
        i -= 1
    if not frac:
        return None, text, max(dists or [99.0])

    intpart = list(frac)
    if i >= 0 and items[i][1] <= DOT_MAX_AREA:      # 墨点
        j = i - 1
        head: list[str] = []
        while j >= 0 and labels[j] in DIGITS and items[j][1] > DOT_MAX_AREA:
            head.insert(0, labels[j])
            j -= 1
        if head:                                    # 前面还有数字 → 是小数点
            intpart, frac, i = head, frac, j
        else:                                       # 前面没数字 → 那是「:」分隔符
            intpart, frac, i = list(frac), [], i - 1
    # 3. 剩下没消费的前缀只允许是「长度:」这类，否则说明有字没认出来，宁可不读
    for k in range(i + 1):
        if labels[k] not in PREFIX_OK:
            return None, text, 99.0

    if not intpart or len(intpart) > 3 or len(frac) > 2:
        return None, text, 99.0
    digit_dists = dists[i + 1:cm]
    if digit_dists and max(digit_dists) > MAX_GLYPH_DIST:
        return None, text, max(digit_dists)
    try:
        val = float(".".join(["".join(intpart), "".join(frac)]) if frac
                    else "".join(intpart))
    except ValueError:
        return None, text, 99.0
    if not 0.0 < val < 1000.0:
        return None, text, 99.0
    return val, text, max(digit_dists or [0.0])


def read_length_detail(img) -> tuple[float | None, str, float]:
    """返回 (长度, 认出来的整行字, 最差单字距离)。认不出返回 (None, 字串, 距离)。"""
    a = rgb_of(img)
    if a.shape[0] < BAND_Y1 or a.shape[1] < BAND_X1:
        return None, "", 99.0
    band = a[BAND_Y0:BAND_Y1, BAND_X0:BAND_X1]
    m = gold_mask(band)
    if m.sum() < 20:
        return None, "", 99.0
    items = split_glyphs(m)
    if not items:
        return None, "", 99.0
    return parse_glyphs(items, load_bank())


def read_length(img) -> float | None:
    return read_length_detail(img)[0]


def find_sell_btn(img) -> tuple[int, int] | None:
    """找「原价出售」按钮中心；找不到返回 None（可能还在播新纪录动画）。"""
    a = rgb_of(img)
    if a.shape[0] < SELL_BAND[1]:
        return None
    y0, y1 = SELL_BAND
    band = a[y0:y1].astype(np.int16)
    r, g, b = band[..., 0], band[..., 1], band[..., 2]
    m = ((g > 105) & (g - r > 40) & (g - b > 20)).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for k in range(1, n):
        x, y, w, h, ar = (int(v) for v in st[k])
        if ar < SELL_MIN_AREA or w < SELL_MIN_W or h < SELL_MIN_H:
            continue
        if best is None or x < best[0]:
            best = (x, y, w, h)
    if best is None:
        return None
    x, y, w, h = best
    return (x + w // 2, y + y0 + h // 2)
