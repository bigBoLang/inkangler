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
    2. 从 `M` 往前收「数字 / 墨点」，最左那个孤立墨点是「长度:」的冒号，丢掉；
    3. 剩下的墨点若两边都有数字就是小数点；**墨点糊掉/消失时改用间距兜底**：
       两个数字之间空出一个明显偏大的缝，那里就是小数点。
  这样即使冒号/小数点认错（两者模板距离只有 0.01），读数也不会错。
* 模板由 36 张历史弹窗截图（`shots/dialogs/d000~d035`）训练，
  留一验证见 `tools/lentrain.py`。字形匹配用 1−IoU（只看墨迹重合度），
  比「全画布平均绝对差」灵敏得多——后者会被 90% 的空白稀释。
  训练时还会把这些截图按不同窗口宽度重放一遍抓图缩放，收进退化字形。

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

# 文字带：高度固定 34px，但**纵向位置自动找**（见 text_band）。
# 游戏更新后这一行整体上移/下移过（旧版墨迹顶部在 498，新版在 492），
# 写死 y 会切到字；直接放宽又会把左边的图标、下面的金币行卷进来。
BAND_Y0, BAND_Y1 = 488, 522
BAND_H = BAND_Y1 - BAND_Y0
# 在这段里找这一行金字（避开标题、鱼名和下面的金币行）
SEARCH_Y0, SEARCH_Y1 = 462, 538
# x 放到 165：三位整数 + 一位小数（`102.5`）时整行最长，最左会到 210 附近
BAND_X0, BAND_X1 = 165, 390

# 两套界面布局：微信小程序（原标定）/ 雷电模拟器安卓版。
# 安卓版没有小程序标题栏，结算弹窗整体上移（约 30~45px）：
#   * 长度那行在 y≈445~490 之间，所以把纵向搜索段放宽到 410~540（text_band
#     会自己找最密的那一行金字，不依赖写死的 y）；
#   * 「原价出售」按钮也跟着上移，搜索带放宽到 500~640。
# 具体数值等用雷电版真实结算弹窗帧复核（2026-12-21）。
LAYOUTS: dict[str, dict] = {
    "wechat": {
        "band_h": BAND_H, "search_y": (SEARCH_Y0, SEARCH_Y1),
        "band_x": (BAND_X0, BAND_X1), "sell_band": (548, 636),
    },
    "ldplayer": {
        # 实测（雷电版结算弹窗）：长度金字行 y≈462~485，出售按钮 y 547~588
        "band_h": BAND_H, "search_y": (410, 540),
        "band_x": (BAND_X0, BAND_X1), "sell_band": (510, 610),
    },
}


def layout(kind: str | None = None) -> dict:
    from . import win
    return LAYOUTS.get(kind or win.game_kind(), LAYOUTS["wechat"])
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

# 标定尺寸。所有 ROI 都是按 552x991 写死的；live 抓到的帧未必正好这么大
# （窗口被缩放 / 高 DPI / 不同抓图路径），倍率一变固定的 16x26 画布和
# DOT_MAX_AREA 就错位，实测 0.8 倍时 76.6 会读成 766、小数点丢失。
# 抓到的整幅图是「等比缩放」，所以量画面宽度算出倍率，把对应的小带
# 缩回标定尺寸再走原流程即可，不用去猜字高。
CALIB_W, CALIB_H = 552, 991
SCALE_LO, SCALE_HI = 0.4, 3.0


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


BASELINE = 20          # 所有字共用的基线所在行（画布内）


def glyph(m: np.ndarray, x0: int, x1: int) -> np.ndarray | None:
    """把一个字放进 CW×CH 画布，**按墨迹基线对齐**。

    不能保留字在行内的绝对 y：游戏更新/换窗口尺寸后这一行整体上移或下移几像素
    （实测老截图数字顶在 y0=10，新版本变成 y0=4），保留绝对 y 会让模板和输入
    整体错开、整行都认不出。数字和汉字共用基线，所以把墨迹底边钉在 BASELINE
    上即可，垂直位移完全不影响匹配。
    """
    sub = m[:, x0:x1]
    ys = np.nonzero(sub.sum(1))[0]
    if not len(ys):
        return None
    y0, y1 = int(ys[0]), int(ys[-1]) + 1
    sub = sub[y0:y1]
    h = sub.shape[0]
    w = min(sub.shape[1], CW)
    if h <= 0 or w <= 0 or h > CH:
        return None
    top = max(0, min(BASELINE - h, CH - h))
    canvas = np.zeros((CH, CW), np.uint8)
    canvas[top:top + h, :w] = sub[:h, :w]
    return canvas


# 标定尺寸。所有 ROI 都是按 552x991 写死的；live 抓到的帧未必正好这么大
# （窗口被缩放 / 高 DPI / PrintWindow 与屏幕截图混用不同倍率），倍率一变，
# 固定的 16x26 画布和 DOT_MAX_AREA 就错位。抓到的整幅图是「等比缩放」，
# 所以按画面宽度算出倍率，把要读的小带缩回标定尺寸再走原流程即可。
def estimate_scale(img) -> float:
    """按画面宽度估当前帧相对标定尺寸的倍率（1.0 = 552 宽）。"""
    a = rgb_of(img)
    s = a.shape[1] / float(CALIB_W)
    return float(min(max(s, SCALE_LO), SCALE_HI))


def scale_band(a: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """按画面倍率把标定坐标里的一个带裁出来，并缩回标定大小。"""
    s = estimate_scale(a)
    sy0, sy1 = int(round(y0 * s)), int(round(y1 * s))
    sx0, sx1 = int(round(x0 * s)), int(round(x1 * s))
    sy0 = max(0, min(sy0, a.shape[0] - 1))
    sx0 = max(0, min(sx0, a.shape[1] - 1))
    sy1 = max(sy0 + 1, min(sy1, a.shape[0]))
    sx1 = max(sx0 + 1, min(sx1, a.shape[1]))
    band = a[sy0:sy1, sx0:sx1]
    th, tw = y1 - y0, x1 - x0
    if band.shape[0] != th or band.shape[1] != tw:
        band = cv2.resize(band, (tw, th), interpolation=cv2.INTER_LINEAR)
    return band


def text_band(a: np.ndarray, lay: dict | None = None) -> np.ndarray:
    """裁出「长度:xx.xCM」那一行，并缩到标定大小。

    纵向位置不写死：先在 SEARCH_Y0~SEARCH_Y1 里按「行墨量」找出这一行金字
    （取最密的一行，再向上下扩成连续段），然后以它为准裁一个固定高的带。
    这样游戏把这一行上下挪几像素也能读，同时不会把旁边的图标、金币行卷进来。
    """
    lay = lay or layout()
    search_y0, search_y1 = lay["search_y"]
    band_x0, band_x1 = lay["band_x"]
    s = estimate_scale(a)
    ys0 = max(0, int(round(search_y0 * s)))
    ys1 = min(a.shape[0], int(round(search_y1 * s)))
    xs0 = max(0, int(round(band_x0 * s)))
    xs1 = max(xs0 + 1, min(a.shape[1], int(round(band_x1 * s))))
    win = max(1, int(round(lay["band_h"] * s)))
    top = ys0
    if ys1 > ys0:
        m = gold_mask(a[ys0:ys1, xs0:xs1])
        rows = m.sum(1)
        if rows.size and rows.max() >= 5:
            thr = max(4, int(rows.max() * 0.15))
            on = rows >= thr
            i = int(rows.argmax())
            lo = i
            while lo > 0 and on[lo - 1]:
                lo -= 1
            top = ys0 + lo - int(round(6 * s))
    top = max(0, min(top, a.shape[0] - 1))
    band = a[top:min(top + win, a.shape[0]), xs0:xs1]
    th, tw = lay["band_h"], band_x1 - band_x0
    if band.shape[0] != th or band.shape[1] != tw:
        band = cv2.resize(band, (tw, th), interpolation=cv2.INTER_LINEAR)
    return band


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


def split_glyphs(m: np.ndarray) -> list[tuple[np.ndarray, int, int, int]]:
    """按列投影切字，返回 [(字形画布, 墨量, x0, x1), ...]。"""
    out: list[tuple[np.ndarray, int, int, int]] = []
    for x0, x1 in col_runs(m):
        g = glyph(m, x0, x1)
        if g is not None:
            out.append((g, int(g.sum()), x0, x1))
    return out


DIGITS = set("0123456789")
# 「长度」两个字和冒号可能被文字带左边界切掉一部分，认成什么都不该紧挨在数字左边；
# 这里列出可以安全忽略的前缀字。
PREFIX_OK = {"长", "度", ":", ".", ""}

# 归一化后的单字间距（数字笔画结束到下一个数字起点）通常 2~3px。小数点本身
# 只有 2px 宽，小窗口被放大抓图后常常糊掉甚至整段消失，于是「76.6」读成「766」。
# 所以小数点不靠墨点、而靠**间距**兜底：没有墨点可认时，哪两个数字之间空出
# 一个明显偏大的缝（≥ GAP_DOT），那里就是小数点。
GAP_DOT = 6


def parse_glyphs(items: list[tuple[np.ndarray, int, int, int]],
                 bank: dict[str, np.ndarray]) -> tuple[float | None, str, float]:
    """按 `长度:整数[.小数]CM` 的结构解析切好的字形。

    items 每个元素是 (字形画布, 墨量, x0, x1)。返回 (值, 认出来的字串, 最差单字距离)；
    结构不完整就返回 (None, 字串, 距离)。
    """
    labels: list[str] = []
    dists: list[float] = []
    for g, area, _x0, _x1 in items:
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

    # 2. 从 M 往左收「数字 / 墨点」，直到遇到别的字
    block: list[int] = []
    i = cm - 1
    while i >= 0:
        is_digit = labels[i] in DIGITS and items[i][1] > DOT_MAX_AREA
        is_dot = items[i][1] <= DOT_MAX_AREA
        if not (is_digit or is_dot):
            break
        block.insert(0, i)
        i -= 1
    if not block:
        return None, text, max(dists or [99.0])

    # 3. 去掉最左边孤立的墨点（那是「长度:」的冒号：它左边没有数字）
    while block and items[block[0]][1] <= DOT_MAX_AREA:
        block.pop(0)
    # 去掉最右边孤立的墨点（「CM」前不该有小数点）
    while block and items[block[-1]][1] <= DOT_MAX_AREA:
        block.pop()
    digits = [k for k in block if items[k][1] > DOT_MAX_AREA]
    dots = [k for k in block if items[k][1] <= DOT_MAX_AREA]
    if not digits:
        return None, text, max(dists or [99.0])

    # 4. 定小数点：优先用真的墨点；墨点糊掉/消失时用间距补
    split_at = None            # 小数点在 block 里的下标（其右边是小数部分）
    if len(dots) == 1:
        d = dots[0]
        pos = block.index(d)
        if 0 < pos < len(block) - 1:        # 两边都有字 → 是小数点
            split_at = pos
    elif len(dots) > 1:
        # 多个墨点：取最靠右且两边都有数字的那个（更可能是小数点）
        for d in reversed(dots):
            pos = block.index(d)
            if 0 < pos < len(block) - 1:
                split_at = pos
                break
    if split_at is None:
        # 间距法：找相邻数字之间「笔画结束→下一笔画开始」缝隙最大的那对，
        # 缝隙 ≥ GAP_DOT 就是小数点糊掉/消失留下的空位
        best_gap = None
        for a_i in range(len(digits) - 1):
            a_k, b_k = digits[a_i], digits[a_i + 1]
            gap = items[b_k][2] - items[a_k][3]
            if best_gap is None or gap > best_gap[0]:
                best_gap = (gap, a_i)
        if best_gap and best_gap[0] >= GAP_DOT:
            a_i = best_gap[1]
            # 把小数点插到第 a_i 个数字之后（允许落在第一个数字后面）
            a_k = digits[a_i]
            pos = block.index(a_k)
            if pos < len(block) - 1:
                split_at = pos + 1
    if split_at is None:
        intpart = [labels[k] for k in digits]
        frac: list[str] = []
    else:
        intpart = [labels[k] for k in block[:split_at] if items[k][1] > DOT_MAX_AREA]
        frac = [labels[k] for k in block[split_at:] if items[k][1] > DOT_MAX_AREA]
    # 5. 剩下没消费的前缀只允许是「长度:」这类，否则说明有字没认出来，宁可不读
    for k in range(i + 1):
        if labels[k] not in PREFIX_OK:
            return None, text, 99.0

    if not intpart or len(intpart) > 3 or len(frac) > 2:
        return None, text, 99.0
    digit_dists = [dists[k] for k in digits]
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


def read_length_detail(img, lay: dict | None = None) -> tuple[float | None, str, float]:
    """返回 (长度, 认出来的整行字, 最差单字距离)。认不出返回 (None, 字串, 距离)。"""
    band = text_band(rgb_of(img), lay)
    m = gold_mask(band)
    if m.sum() < 20:
        return None, "", 99.0
    items = split_glyphs(m)
    if not items:
        return None, "", 99.0
    return parse_glyphs(items, load_bank())


def read_length(img, lay: dict | None = None) -> float | None:
    return read_length_detail(img, lay)[0]


def find_sell_btn(img, lay: dict | None = None) -> tuple[int, int] | None:
    """找「原价出售」按钮中心（返回标定坐标）；找不到返回 None（可能还在播新纪录动画）。"""
    lay = lay or layout()
    a = rgb_of(img)
    y0, y1 = lay["sell_band"]
    band = scale_band(a, y0, y1, 0, CALIB_W).astype(np.int16)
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
    # 返回标定坐标：PostInput.click 会按窗口实际大小再换算一次
    return (x + w // 2, y + y0 + h // 2)
