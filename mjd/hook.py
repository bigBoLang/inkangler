"""遛鱼小游戏的闭环控制器。

机制（实测标定）
----------------
* 点住转盘中心约 1.5 秒再松开 = 抛竿；咬钩时间不定（1~15 秒），之后
  转盘外圈出现弧形轨道。
* 轨道上的元素（都在转盘外圈同一条半径带上）：
    - 蓝色「捕获区」：一段约 68° 的亮带。按住左键 → 以约 +100°/s 向右
      （φ 增大）移动；松开 → 以约 −140°/s 向左移动。两端会被轨道长度截断，
      所以它的中心只能落在 φ≈35~145 之间。
    - 金色「进度环」：转盘外面那圈金环（r≈114，比蓝条内一档），从 φ=0 起
      向右被点亮成橙色。鱼被蓝条罩住时以约 +23°/s 增长，没罩住时回落；
      点满一圈鱼就上钩，随后弹结算窗。
    - 「鱼」图标贴在轨道上，自己来回游：向右约 +23°/s，向左约 −35°/s。
* 目标：让蓝条一直罩住鱼，把黄条喂满。

控制
----
误差 e = φ_鱼 − φ_蓝条中心。按住平均 +100°/s、松开 −140°/s，所以要让蓝条
保持不动的占空比是 140/240 ≈ 58%。这里用「期望速度 → 占空比」的连续控制：
    v = clip(kp·e, −130, +90)
    p_hold = (v + 140) / 240
再用一个累加器把它变成逐帧的「按住 / 松开」，避免蓝条在两个极端之间来回撞。
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from . import arc, color, fish, length, ui, win

DIAL = (int(ui.ELEMENTS["bait_count"].x), int(ui.ELEMENTS["bait_count"].y) + 10)
DIM = 128.0          # 老的绝对亮度阈值（只留作日志/兼容，判弹窗改用下面的暗像素占比）
DIM_ROI = (300, 940, 20, 530)
# 判「有弹窗盖着」不再看绝对亮度：不同渔场的背景亮度差很多（实测主界面 103~152），
# 而结算弹窗会把整屏压暗。用「暗像素占比」就与场景无关了：
# 实测弹窗 0.81~0.92，主界面/小游戏只有 0.11~0.16。
DARK_ROI = (180, 940, 8, 544)
DARK_LEVEL = 95
DARK_FRAC = 0.45     # 暗像素超过这个比例 → 认定弹窗开着

# 左侧「自动」齿轮（自动钓鱼开关）的取样框，以及判定「开着」的橙色像素占比。
# 实测关闭时橙色占比 ≈0.18（齿轮是米白的），旁边那块木轮有 0.40，
# 所以取样框必须卡在齿轮上，阈值也不能太低。
AUTO_BOX = (658, 690, 44, 84)
AUTO_ORANGE = 0.45

# 结算弹窗判别：「恭喜获得」标题后面是暖金色光晕，「鱼溜走了」后面是蓝光。
# 取标题那一带，比较 R 与 B 的平均值，两者差 +50 与 -55，分得极开。
RESULT_ROI = (225, 265, 195, 360)
RESULT_RB = -10.0
# 「鱼溜走了」的标题后面是一大片蓝色光晕：标题带里 B-R>40 的像素实测占 **0.72**；
# 「恭喜获得」是暖金光晕，同一占比一律 **0.00**（94 张实测：92 张恭喜获得 + 2 张鱼溜走了）。
# 不能只看整条标题带的平均 R-B：侠客渔场天空本身是亮蓝的，弹窗淡入中间帧/光晕没亮全时
# 平均值会被拉成 -11（实测 d2336 69.2cm 鲟鱼、d2339 7.9cm 小丑鱼的「恭喜获得」都被判成
# escaped，真正跑掉的 d022/d025 是 -55 且蓝像素成片）。看占比就与背景亮度/淡入进度无关。
RESULT_BLUE = 0.25

# 关弹窗用的点击点。注意：弹窗面板本身（约 y 190~690）点它是不关的，
# 得点面板外面的暗色区域。这个点在弹窗打开时一定落在暗区，
# 而在正常钓鱼界面里只是转盘下面的木板，点了无害。
DIALOG_CLICK = (276, 935)

HOLD_V = 100.0       # 按住时蓝条速度 °/s
REL_V = -140.0       # 松开时蓝条速度 °/s
KP = 4.0             # 误差 → 期望速度 的比例
V_LO, V_HI = -130.0, 90.0

# ---- 抛竿力度
# 按住转盘中心时，转盘上方会出现一条大圆弧蓄力条（蓝→金），实测：
#   * 约 0.3s 开始出现金色，之后基本线性增长；
#   * 1.68s 左右涨满并保持到约 3.1s，再按久反而回落（泄力）。
# 所以「满力」= 1.7s，十档 = level/10 × 满力；太短的按住可能不算抛竿，
# 统一兜底到 0.22s。用户可调满力值（UI 里的「满力时长」）。
CAST_MAX = 1.70      # 蓄力条涨满所需的按住时长（秒）
CAST_MIN = 0.22      # 兜底的最短按住时长
CAST_LEVEL = 10      # 默认档位（鱼币模式用满力）
# 松手之后那条蓄力弧还会停留约 0.3s（蓝弧还亮着、金色部分≈刚才的蓄力比例）。
# 轨道识别会把蓝弧当成「轨道」、把金色部分当成「进度」，于是机器人以为小游戏
# 已经开始了，空打两三帧判「鱼跑了」——而且这时候真正的鱼还没咬钩。
# 所以抛竿后先静默这段时间，并且要求连续两帧都看到轨道才算真的开始。
CAST_GRACE = 0.50
# 抛竿后等咬钩：正常 1~15s。偶尔第一竿会因为点击被吞掉/鱼没咬而落空，
# 补抛一次比直接判「鱼箱满了」更稳。等着的时候如果冒出弹窗（鱼箱满/没饵/
# 公告），先关掉再补抛一次；两次都不行才算这一轮失败。
WAIT_MINIGAME = 16.0
WAIT_RETRY = 10.0
# 「有弹窗盖着」要连续暗这么久才算真的。咬钩/进小游戏的过场也会暗一下（实测抛竿后
# 7~9 秒偶尔来一下），v1.2.5 之前一帧暗就 return → 以为出弹窗 → 补抛，表现就是
# 「鱼上钩了但机器人没反应」。真弹窗（鱼箱满/没饵）会一直停在屏幕上，等得起。
DIM_CONFIRM = 0.75   # 秒

# ---- 两种模式
# feed : 喂鱼 —— 只在「长度 > 阈值」时点「原价出售」，小的留进鱼箱
# coins: 鱼币 —— 不看长度，一律直接卖
MODE_FEED = "feed"
MODE_COINS = "coins"
MIN_LEN = 65.0       # 喂鱼模式的长度阈值（cm）
SELL_WAIT_MAX = 5.0  # 结算窗里最多花多久去点「原价出售」
# 公告横幅偶尔会整条盖住「原价出售」。这时按已知坐标盲点一次（单按钮在正中，
# 新纪录双按钮时在左半边），点完再确认画面确实回到钓鱼主界面。
BLIND_BTN = ((280, 591), (189, 591))
# 大赛／活动结算窗只有「积分+N」「额外奖励」「点击任意区域关闭」，
# 没有「原价出售」。找这么久还没有就当作特殊结算窗，直接关掉，
# 不要再空等到 SELL_WAIT_MAX 然后报错。
NO_SELL_GIVEUP = 4.0

# 主界面飘出的「鱼箱空间不足」提示条。它是一条**半透明暗罩**：把身后的天空
# 整体压暗（实测罩内 V≈86、罩外同宽参考带 V≈210，比值 0.41），上面一行白字
# （白字占比 0.14）。
# 为什么不用「均值低」当判据：鱼箱面板里那些**红色鱼块**均值也低（红不算亮），
# 会被当成暗带误报；改成跟正上方同宽的一条比「压暗了多少」就分开了。
BOX_TOAST = (498, 538, 200, 360)      # y0, y1, x0, x1（552x991 标定尺寸）
BOX_REF = (452, 492)                  # 上方同宽的参考带（提示条不会盖到这儿）
BOX_DARK_RATIO = 0.72                 # 罩内/罩外亮度比，超过就不算「压暗一层」
BOX_TOAST_WHITE = 0.015

# 钓鱼主界面判别用的两块 ROI（在下面的 LAYOUTS 里按窗口类型取）
MAIN_ROI = (860, 880, 250, 290)
DIAL_BOX = (720, 830, 215, 340)      # 转盘内圈（木纹 + 鱼饵数量牌）

# ---- 两套界面布局（坐标都是 552x991 标定截图里的像素）
# wechat  : 微信小程序（原标定；窗口顶部带约 80px 的小程序标题栏）
# ldplayer: 雷电模拟器里跑的安卓版（画面占满 9:16，没有小程序标题栏）：
#           底部转盘/鱼箱一带位置基本一致，顶部 UI 上移约 50~100px，
#           鱼箱/售卖面板和结算弹窗也跟着上移、变高（见各模块的 LAYOUTS）。
LAYOUTS: dict[str, dict] = {
    "wechat": {
        "dial": DIAL,
        "auto_box": AUTO_BOX, "auto_orange": AUTO_ORANGE,
        "dark_roi": DARK_ROI, "dark_level": DARK_LEVEL, "dark_frac": DARK_FRAC,
        "result_roi": RESULT_ROI, "result_blue": RESULT_BLUE,
        "dialog_click": DIALOG_CLICK, "blind_btn": BLIND_BTN,
        "box_toast": BOX_TOAST, "box_ref": BOX_REF,
        "box_dark_ratio": BOX_DARK_RATIO, "box_toast_white": BOX_TOAST_WHITE,
        "main_roi": MAIN_ROI, "dial_box": DIAL_BOX,
    },
    "ldplayer": {
        # 转盘（木纹内圈）在 LD 里和微信版几乎重合：(270,820) 仍落在内圈里
        "dial": (270, 820),
        # 「自动」齿轮在 LD 里实测中心约 (56,573)（模板匹配比微信版高约 52px），
        # 取样框卡在齿轮图标上（关=米白，开=橙色）
        "auto_box": (555, 591, 38, 74), "auto_orange": AUTO_ORANGE,
        # 弹窗压暗判据沿用微信标定（雷电版实测结算弹窗 dark_frac 0.90，阈值 0.45 够用）
        "dark_roi": DARK_ROI, "dark_level": DARK_LEVEL, "dark_frac": DARK_FRAC,
        # 结算标题带：雷电版弹窗整体上移约 44px（「恭喜获得」暖金光晕 y 153~209），
        # 微信版 (225,265,195,360) 平移 -44 → (181,221,195,360)
        "result_roi": (181, 221, 195, 360), "result_blue": RESULT_BLUE,
        "dialog_click": DIALOG_CLICK, "blind_btn": ((280, 567), (189, 567)),
        "box_toast": BOX_TOAST, "box_ref": BOX_REF,
        "box_dark_ratio": BOX_DARK_RATIO, "box_toast_white": BOX_TOAST_WHITE,
        "main_roi": MAIN_ROI, "dial_box": DIAL_BOX,
    },
}


def layout(kind: str | None = None) -> dict:
    """取当前游戏窗口对应的界面布局（微信小程序 / 雷电模拟器安卓版）。"""
    return LAYOUTS.get(kind or win.game_kind(), LAYOUTS["wechat"])


def box_full_toast(img, lay: dict | None = None) -> bool:
    """画面里正飘着「鱼箱空间不足」吗。

    要求「这一带比上方明显压暗」+「有白字」两条同时成立，不做字形识别。
    结算弹窗虽然整片更暗，但那个位置没有这行白字（实测 white≈0.000）。
    坐标用标定尺寸（截图统一缩到 552x991，见 win._to_capture_size）。
    """
    lay = lay or layout()
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    y0, y1, x0, x1 = lay["box_toast"]
    band = a[y0:y1, x0:x1]
    ref = a[lay["box_ref"][0]:lay["box_ref"][1], x0:x1]
    vb = float(np.median(band.mean(axis=2)))
    vr = float(np.median(ref.mean(axis=2)))
    if vr < 60.0 or vb > vr * lay["box_dark_ratio"]:
        return False
    b = band.astype(np.int16)
    white = float(((b.min(axis=2) > 195) & (b.max(axis=2) - b.min(axis=2) < 30)).mean())
    return white > lay["box_toast_white"]


def decide(mode: str, val: float | None, tier: str | None,
           sell_colors: set[str], min_len: float) -> tuple[bool, str]:
    """结算时「卖」还是「留」。纯函数，方便单独测。

    优先级：鱼币模式（全卖） > 勾选的颜色（直接卖） > 长度阈值。
    颜色没读出来（tier=None）就退回长度规则，不会因为认不出颜色就乱卖。
    """
    if mode == MODE_COINS:
        return True, "鱼币模式：全卖"
    if tier and tier in sell_colors:
        return True, "颜色 %s（勾了「直接卖」）" % color.NAME.get(tier, tier)
    if val is None:
        return False, "长度没认出来，先留进鱼箱"
    if val > min_len:
        return True, "> %.0f" % min_len
    return False, "≤ %.0f" % min_len


def vote_length(reads: list[float]) -> float | None:
    """多帧读数里挑出可信的那个。

    弹窗淡入时第一帧可能只画了半个数（`62.0` 只看到 `6`）。几帧里出现两次
    相同读数就采信它；全都不一致时退而用最后一帧（画得最全）。
    """
    if not reads:
        return None
    counts: dict[float, int] = {}
    for v in reads:
        k = round(v, 1)
        counts[k] = counts.get(k, 0) + 1
    top = max(counts.values())
    if top >= 2:
        for v in reversed(reads):
            if counts[round(v, 1)] == top:
                return v
    return reads[-1]

# ---- 前馈（把鱼的「规律」用起来）
# 实测：鱼的角速度基本恒定（右 ~+25°/s、左 ~-35°/s，快的到 ±47），到轨道两端才折返。
# 纯比例控制稳态误差 = v鱼/kp ≈ 5~12°，再加上一帧取图/下发的延迟（v鱼×0.15s）
# 实际滞后 15~20°；而捕获区宽度有时只有 30~50°（半宽 15~25°），鱼就一直在区边
# 蹭进蹭出，进度涨不起来（深度越浅涨得越慢：贴边 +9%/s，居中 +17%/s）。
# 所以把估出来的鱼速直接前馈进去，再按延迟把瞄准点往前推一点：
#     u = v鱼 + kp·(鱼 + v鱼·T_LEAD − 蓝条中心)
# 稳态时蓝条中心就压着「鱼 + v鱼·T_LEAD」，正好补掉延迟。
T_LEAD = 0.15        # 前馈提前量（秒），约等于一帧的取图+处理+下发延迟
FF_WINDOW = 0.35     # 估鱼速用的时间窗（秒）；一折返，窗口内均值自然过零，不会暴冲
FF_MAX = 70.0        # 前馈速度上限 °/s（防止误检把蓝条甩飞）
FF_LOST = 0.45       # 连续这么久看不到鱼，就把前馈清零

# 跳变误检剔除：**默认关**。实测「相邻两帧鱼跳 40°」几乎都不是误检，而是
# 机器被别的程序挤满时游戏自己掉帧 / 我们这一帧卡了一两秒——跳的幅度正是鱼在
# 那段真实时间里游出来的。此时把观测丢掉反而跟丢。留个开关方便以后在
# 「画面干净、帧率稳定」的场合再验证。
JUMP_GUARD = True
JUMP_BASE = 32.0     # °，基础容差
JUMP_RATE = 60.0     # 每多 1 秒帧间隔，多给这么多度
JUMP_MAX = 90.0      # °，封顶。轨道左端那个「带眼白的装饰」在 φ≈2~35，
                     # 离右端的真鱼 100°+，封在 90° 就永远进不来
REACQUIRE = 2.5      # s，盲了这么久就认了：清空历史、重新锚定（避免永久锁死）
PRED_KEEP = 0.7      # 丢了鱼之后，最多靠外推顶这么久（秒）

# 宝箱遮挡回退：find_fish 空时用放宽门槛再扫一次，但只接受「外推落点
# ±OCCL_TOL」内的候选。实测所有能救回的帧 Δ 都在 1~7.5°，越界的反例
# 是 11°/19°/21°（那是宝箱本身或左端装饰），9° 正好把两者分开。
OCCL_AREA_MIN = 50
OCCL_EYE_MIN = 4
OCCL_TOL = 9.0


class FishTracker:
    """在线估计鱼的角速度（最小二乘斜率），给控制器做前馈；顺带剔除跳变误检。

    鱼一段直游时速度很稳，所以窗口取 0.55s 足够滤掉 ±1° 的量化噪声；
    折返时窗口里前后两段正负抵消，斜率平滑过零，正好当作「先别动」。

    另外鱼「匀速直线 ~3s 才折返」意味着：偶尔一两帧看不到鱼时，
    用上次位置 + 速度外推出来的落点比「松开不管」准得多，所以提供了 predict()。
    """

    def __init__(self, window: float = FF_WINDOW, v_max: float = FF_MAX,
                 lost: float = FF_LOST, pred_keep: float = PRED_KEEP,
                 jump_guard: bool = JUMP_GUARD):
        self.window = window
        self.v_max = v_max
        self.lost = lost
        self.pred_keep = pred_keep
        self.jump_guard = jump_guard
        self.hist: deque[tuple[float, float]] = deque()
        self.v = 0.0
        self.t_seen = 0.0
        self.phi: float | None = None      # 最近一次被采信的鱼位置
        self.t_phi = 0.0

    def accept(self, t: float, phi: float | None) -> bool:
        """这个观测像真的吗？离上一次采信的位置太远就当成误检丢掉。

        容差随「距上次采信的间隔」线性放大：真机 70ms 一帧时只有 ~36°，
        足够挡掉 110°+ 的瞬间误跳（宝箱盖住鱼后 find_fish 会选到轨道左端
        的装饰）；而机器掉帧/卡了 1 秒时鱼最多游 40°，容差已放到 ~92°，
        不会把真位移当成误检。没有「过期就全信」的旁路——否则刚好卡在
        0.7s 后面的第一帧误检又会被放进来。
        """
        if phi is None:
            return False
        if not self.jump_guard:
            return True
        if self.phi is None:
            return True
        if t - self.t_phi > REACQUIRE:
            # 盲了 2.5 秒：外推早就过期了，此时任何观测都比「继续瞄着老位置」强。
            return True
        tol = min(JUMP_MAX, JUMP_BASE + JUMP_RATE * max(0.0, t - self.t_phi))
        return abs(phi - self.phi) <= tol

    def update(self, t: float, phi: float | None) -> float:
        if phi is None:
            if self.t_seen and t - self.t_seen > self.lost:
                self.hist.clear()
                self.v = 0.0
            return self.v
        self.t_seen = t
        if self.t_phi and t - self.t_phi > REACQUIRE:
            self.hist.clear()      # 中断太久：前面那段速度不能拿来外推了
            self.v = 0.0
        self.phi, self.t_phi = phi, t
        self.hist.append((t, phi))
        while self.hist and t - self.hist[0][0] > self.window:
            self.hist.popleft()
        if len(self.hist) >= 3:
            ts = np.array([h[0] for h in self.hist])
            ps = np.array([h[1] for h in self.hist])
            ts = ts - ts.mean()
            den = float((ts * ts).sum())
            if den > 1e-6:
                v = float((ts * (ps - ps.mean())).sum() / den)
                self.v = float(np.clip(v, -self.v_max, self.v_max))
        return self.v

    def predict(self, t: float) -> float | None:
        """看不到鱼时，用「上次位置 + 匀速外推」顶上；太久没见就放弃。"""
        if self.phi is None or t - self.t_phi > self.pred_keep:
            return None
        return float(np.clip(self.phi + self.v * (t - self.t_phi), 0.0, 176.0))

    def reset(self) -> None:
        self.hist.clear()
        self.v = 0.0
        self.t_seen = 0.0
        self.phi = None
        self.t_phi = 0.0


def brightness(img) -> float:
    a = np.asarray(img.convert("L"), dtype=np.float32)
    return float(a[DIM_ROI[0]:DIM_ROI[1], DIM_ROI[2]:DIM_ROI[3]].mean())


def dark_frac(img, lay: dict | None = None) -> float:
    """整块画面里「暗像素」的比例。弹窗把它压到 0.8 以上，钓鱼界面只有 0.1 出头。"""
    lay = lay or layout()
    a = np.asarray(img.convert("L"), dtype=np.float32)
    y0, y1, x0, x1 = lay["dark_roi"]
    roi = a[y0:y1, x0:x1]
    return float((roi < lay["dark_level"]).mean())


def dialog_open(img, lay: dict | None = None) -> bool:
    """有没有结算/提示弹窗盖着画面。与渔场背景亮暗无关。"""
    lay = lay or layout()
    return dark_frac(img, lay) >= lay["dark_frac"]


# 钓鱼主界面判别。
# 老判据：转盘下方那块木头（没有文字，颜色很稳定，实测 (95,66,48)）。
# 但紫霞渔场（以及可能还有别的场景）脚下是**石头台子**，木头判据直接失效，
# 于是 run_once 以为「不在钓鱼界面」→ 整轮被跳过，表现就是「切渔场后不钓了」。
# 所以再加一条与场景无关的判据：中间那个木纹转盘（UI 元素，各渔场都一样）。
def _mean_rgb(a: np.ndarray, box) -> tuple[float, float, float]:
    y0, y1, x0, x1 = box
    p = a[y0:y1, x0:x1].reshape(-1, 3).mean(axis=0)
    return float(p[0]), float(p[1]), float(p[2])


def _deck_wood(a: np.ndarray, lay: dict | None = None) -> bool:
    lay = lay or layout()
    r, g, b = _mean_rgb(a, lay["main_roi"])
    return (r > 60 and 1.25 < r / max(g, 1.0) < 1.65
            and 1.2 < g / max(b, 1.0) < 1.6 and r - b > 25)


def _dial_wood(a: np.ndarray, lay: dict | None = None) -> bool:
    """转盘内圈是暖棕色木纹：各渔场实测 r≈133~140, g≈102~109, b≈72~81。

    上界卡在 180/150/90：天赋页那块金色转盘（r≈220, g≈182）看着也像「暖色」，
    但它不是钓鱼界面，别让它混进来。
    """
    lay = lay or layout()
    r, g, b = _mean_rgb(a, lay["dial_box"])
    return (90 < r < 180 and g < 150 and 1.10 < r / max(g, 1.0) < 1.50
            and r - b > 35 and g - b > 15)


def main_screen(img, lay: dict | None = None) -> bool:
    lay = lay or layout()
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    return _deck_wood(a, lay) or _dial_wood(a, lay)


def classify_dialog(img, lay: dict | None = None) -> str:
    """分辨结算弹窗是「恭喜获得」还是「鱼溜走了」。

    判据是标题带里「成片的蓝色光晕」占比（B-R>40），不是整条带的平均 R-B ——
    平均 R-B 会被渔场本身的亮蓝天空/弹窗淡入进度拉偏，侠客渔场实测误判过两竿。
    """
    lay = lay or layout()
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    y0, y1, x0, x1 = lay["result_roi"]
    band = a[y0:y1, x0:x1]
    blue = float(((band[..., 2] - band[..., 0]) > 40.0).mean())
    return "escaped" if blue >= lay["result_blue"] else "caught"


@dataclass
class Observation:
    t: float
    present: bool
    bright: float
    dim: bool = False           # 有弹窗盖着（暗像素判据）
    zone: tuple[float, float] = (0.0, 0.0)
    prog: float = 0.0
    fish: float | None = None
    eye: int = 0
    geom: arc.Geometry | None = None

    @property
    def zc(self) -> float:
        return (self.zone[0] + self.zone[1]) / 2.0

    @property
    def zlen(self) -> float:
        return self.zone[1] - self.zone[0]

    @property
    def covered(self) -> bool:
        return self.fish is not None and self.zone[0] <= self.fish <= self.zone[1]


@dataclass
class Attempt:
    n: int = 0
    samples: list[Observation] = field(default_factory=list)
    result: str = ""          # 'caught' | 'escaped' | 'gone' | 'no-minigame' | 'timeout'
    note: str = ""
    length: float | None = None   # 结算窗里读到的鱼长（cm）
    action: str = ""              # 'sold' | 'kept' | 'scored' | 'unknown'
    box_full: bool = False        # 抛竿后飘出过「鱼箱空间不足」（不用等两竿才知道）


class HookBot:
    def __init__(self, act: bool = True, kp: float = KP, cast_secs: float | None = None,
                 log: Callable[[str], None] = print, keep_frames: bool = False,
                 max_secs: float = 60.0, dialog_dir=None, lead: float = T_LEAD,
                 feedforward: bool = True, jump_guard: bool = JUMP_GUARD,
                 cast_level: int = CAST_LEVEL, cast_max: float = CAST_MAX,
                 mode: str = MODE_COINS, min_len: float = MIN_LEN,
                 sell_colors: set[str] | None = None,
                 should_stop: Callable[[], bool] | None = None,
                 on_event: Callable[[dict], None] | None = None,
                 disable_auto: bool = True):
        self.w = win.find_game_window("墨迹大侠")
        self.lay = layout()
        self.dial = tuple(self.lay["dial"])
        self.pi = win.PostInput(self.w)
        self.act = act
        if act:
            # 权限不够的话（微信以管理员身份运行），后面点哪儿都没反应，
            # 不如在最开始就说清楚。
            reason = win.input_blocked(self.w)
            if reason:
                raise RuntimeError(reason)
        self.kp = kp
        # 抛竿：给了 cast_secs 就按秒数（老用法），否则按档位算
        self.cast_max = float(cast_max)
        self.cast_level = int(max(1, min(10, cast_level)))
        self.cast_secs = (float(cast_secs) if cast_secs
                          else max(CAST_MIN, self.cast_max * self.cast_level / 10.0))
        self.mode = mode
        self.min_len = float(min_len)
        # 勾选的颜色：钓上来直接卖，不看长度；没勾的仍按长度判断。
        # 只在喂鱼模式生效，鱼币模式本来就全卖。
        self.sell_colors = set(sell_colors or ())
        self.should_stop = should_stop
        self.on_event = on_event
        self.max_secs = max_secs
        self.dialog_dir = dialog_dir
        self.dialog_n = 0
        if dialog_dir is not None and Path(dialog_dir).exists():
            nums = [int(p.stem[1:]) for p in Path(dialog_dir).glob("d*.png")
                    if p.stem[1:].isdigit()]
            self.dialog_n = (max(nums) + 1) if nums else 0
        self.log = log
        if disable_auto and act:
            self._disable_auto_fishing()
        self.keep_frames = keep_frames
        self.down = False
        self.acc = 0.0
        self.frames: list = []
        self.lead = lead
        self.feedforward = feedforward
        self.trk = FishTracker(jump_guard=jump_guard)
        # 统计：跟得准不准（|误差| 均值）与覆盖深度均值，用来量化效果
        self.stat_n = 0
        self.stat_abs_e = 0.0
        self.stat_depth = 0.0
        self.stat_lag = 0.0
        self.stat_rej = 0     # 这一轮被当误检丢掉的帧
        self.stat_pred = 0    # 这一轮靠外推顶上的帧
        self.stat_occl = 0    # 这一轮靠放宽门槛从宝箱遮挡里捞回的帧
        # 耗时统计：看循环到底卡在哪个阶段（机器被别的程序占满时最有用）
        self.t_grab: list[float] = []
        self.t_ana: list[float] = []
        self.t_find: list[float] = []
        self.t_gap: list[float] = []
        self.t_last = 0.0
        self.wait_dim = False     # wait_minigame 是不是因为弹窗（鱼箱满/没饵）才结束
        self.box_full = False     # 上一竿有没有飘出「鱼箱空间不足」

    def _disable_auto_fishing(self) -> None:
        """看一眼游戏内置「自动钓鱼」开关是不是开着。

        开着的时候游戏自己抛竿/自己遛鱼，我们 PostMessage 的点击会被它吃掉，
        表现就是「抛竿完全没反应」。这个按钮**不响应** PostMessage（试过单击、
        长按都不行），所以这里只做检测和提示，不盲点——盲点只会点到旁边的木轮上。

        位置：左侧竖排最下面那个齿轮（552x991 坐标约 (63, 673)），
        开 = 橙色，关 = 米白/灰。
        """
        if not self.act:
            return
        try:
            img = self.grab()
            a = np.asarray(img.convert("RGB")).astype(np.int16)
            y0, y1, x0, x1 = self.lay["auto_box"]
            p = a[y0:y1, x0:x1]
            r, g, b = p[..., 0], p[..., 1], p[..., 2]
            orange = ((r > 150) & (r - g > 45) & (r - b > 70)).mean()
            if float(orange) >= self.lay["auto_orange"]:
                self.log("  [注意] 左侧「自动」按钮是橙色（自动钓鱼开着）：它会让抛竿没反应")
                self.log("  请手动点一下游戏里的「自动」把它关掉，程序这边点不动它")
            else:
                self.log("  「自动」是关闭状态（正常）")
        except Exception as e:
            self.log(f"  检查自动钓鱼出错：{e}")

    # ---------------------------------------------------------------- 基础
    def grab(self):
        img = win.grab_window(self.w)
        note = win.capture_note()
        if note:
            self.log("  " + note)
        return img

    def observe(self, prev_phi: float | None = None) -> tuple[Observation, object]:
        t0 = time.perf_counter()
        img = self.grab()
        t1 = time.perf_counter()
        t = time.time()
        st = arc.analyze(img)
        t2 = time.perf_counter()
        o = Observation(t=t, present=st.present, bright=brightness(img),
                        dim=dialog_open(img), geom=st.geom)
        if st.present:
            o.zone = st.zone_span
            o.prog = st.prog_frac
            fh = fish.find_fish(img, st.geom, prev_phi=prev_phi, topk=1)
            if not fh:
                # 宝箱把鱼盖住时 find_fish 会返回空（鱼身被切成碎片、眼白被盖掉）。
                # 用放宽门槛再扫一次，但只认离「外推落点」±OCCL_TOL 内的候选，
                # 免得选中轨道左端那个带眼白的装饰，把瞄准点甩到 100° 开外。
                ref = self.trk.predict(t)
                if ref is None:
                    ref = prev_phi
                if ref is not None:
                    fh = fish.find_fish(img, st.geom, prev_phi=ref, topk=1,
                                        area_min=OCCL_AREA_MIN, eye_min=OCCL_EYE_MIN)
                    if fh:
                        fh = [h for h in fh
                              if abs((h.phi - ref + 180.0) % 360.0 - 180.0) <= OCCL_TOL]
                    if fh:
                        self.stat_occl += 1
            if fh:
                o.fish = fh[0].phi
                o.eye = fh[0].eye
        t3 = time.perf_counter()
        self.t_grab.append((t1 - t0) * 1000)
        self.t_ana.append((t2 - t1) * 1000)
        self.t_find.append((t3 - t2) * 1000)
        return o, img

    def press(self):
        if self.act and not self.down:
            self.pi.down(*self.dial)
            self.down = True

    def release(self):
        if self.act and self.down:
            self.pi.up(*self.dial)
            self.down = False

    def sync_up(self):
        """不管我们以为按没按住，都补发一次「松开」。

        按住状态只存在我们这个进程里：万一上一竿在按住时就结束了、或者中途被
        打断，脚本以为「按着」而游戏以为「松开了」（或反过来），蓝条就会不听话。
        每竿开始时无条件下发一次抬起，保证两边状态一致——单独一个抬起消息
        不会被当成点击（点击必须是按下+抬起）。
        """
        if self.act:
            self.pi.up(*self.dial)
        self.down = False

    def click(self, x: int, y: int):
        if self.act:
            self.pi.click(x, y)
        else:
            time.sleep(0.05)

    def _stopping(self) -> bool:
        """UI 上点了「停止」吗。每轮遛鱼的循环里都会看一眼，能马上松手退出。"""
        return bool(self.should_stop and self.should_stop())

    def fps(self, n: int = 60) -> float:
        """最近 n 帧的中位帧率（UI 上实时显示，低于 8fps 说明机器被占满了）。"""
        if not self.t_gap:
            return 0.0
        med = float(np.median(self.t_gap[-n:]))
        return 1000.0 / max(med, 0.01)

    # ---------------------------------------------------------------- 状态判定
    def settle_dialogs(self, tries: int = 5) -> int:
        """关掉当前弹窗，返回关掉几个。"""
        n = 0
        for _ in range(tries):
            img = self.grab()
            if not dialog_open(img):
                break
            self.click(*self.lay["dialog_click"])
            n += 1
            time.sleep(0.5)
        return n

    def cast(self) -> None:
        self.pi.down(*self.dial)
        self.down = True
        time.sleep(self.cast_secs)
        self.pi.up(*self.dial)
        self.down = False

    def wait_minigame(self, timeout: float = WAIT_MINIGAME, verbose: bool = True,
                      grace: float = 0.0) -> Observation | None:
        """等轨道出现。咬钩时间 1~15s 都可能，所以等久一点。

        `grace`：抛竿后先忽略这么多秒——刚松手时那条蓄力弧还亮着，
        蓝弧会被当成「轨道」、金色部分被当成「进度」，于是机器人以为小游戏
        已经开始、空打几帧就判「鱼跑了」，而真正的鱼还没咬钩。
        另外要求连续两帧都识别到轨道才返回，避免一闪而过的残影。
        """
        t0 = time.time()
        last = 0.0
        gate = 0
        dim_since = 0.0
        self.wait_dim = False
        while time.time() - t0 < timeout:
            if self._stopping():
                return None
            o, img = self.observe()
            now = time.time()
            if o.dim:
                # 一帧暗不算弹窗：咬钩/进小游戏的过场也会暗一下（实测抛竿后 7~9 秒
                # 偶尔来一下，一帧就 return 的话鱼上钩了机器人却没反应）。
                # 真弹窗会一直停着，连续暗够 DIM_CONFIRM 才认。
                if not dim_since:
                    dim_since = now
                if now - dim_since >= DIM_CONFIRM:
                    self._save_dbg(img, "dim")
                    self.wait_dim = True
                    return None        # 出弹窗了（鱼箱满 / 没饵）
                time.sleep(0.05)
                continue
            dim_since = 0.0
            if box_full_toast(img):
                self.box_full = True   # 提示条只飘 1 秒，必须逐帧看，事后截图是空的
            if time.time() - t0 < grace:
                time.sleep(0.05)
                continue
            if o.present and o.zone[1] > o.zone[0] + 25:
                gate += 1
                if gate >= 2:
                    return o
            else:
                gate = 0
            el = time.time() - t0
            if verbose and el - last >= 2.0:
                last = el
                self.log("  ...等咬钩 %4.1fs bright=%5.1f present=%s" % (el, o.bright, o.present))
            time.sleep(0.05)
        self._save_dbg(img, "nomini")
        return None

    def _save_dbg(self, img, tag: str) -> None:
        """把「没等到小游戏 / 确认弹窗」那一刻的画面存下来，事后能看现场。

        存到 dialog_dir 旁边：DATA/dialogs/live → DATA/dbg/<tag>_日期_时间.png。
        """
        if self.dialog_dir is None:
            return
        try:
            d = Path(self.dialog_dir).parent.parent / "dbg"
            d.mkdir(parents=True, exist_ok=True)
            img.save(d / ("%s_%s.png" % (tag, time.strftime("%Y%m%d_%H%M%S"))))
        except Exception:
            pass

    # ---------------------------------------------------------------- 主循环
    def fight(self, max_secs: float = 60.0, verbose: bool = True) -> Attempt:
        at = Attempt()
        t0 = time.time()
        prev_phi: float | None = None
        gone = 0
        full = 0
        miss = 0
        best = 0.0
        best_t = 0.0
        self.acc = 0.5
        self.t_last = 0.0
        while time.time() - t0 < max_secs:
            if self._stopping():
                at.result = "stopped"
                break
            t_loop = time.perf_counter()
            o, img = self.observe(prev_phi)
            if self.t_last:
                self.t_gap.append((t_loop - self.t_last) * 1000)
            self.t_last = t_loop
            at.samples.append(o)
            if self.keep_frames:
                self.frames.append(img)

            # 先剔除跳变误检：明显不合理的观测当没看见，用外推顶着
            raw = o.fish if (o.present and o.fish is not None) else None
            if raw is not None and not self.trk.accept(o.t, raw):
                raw = None
                self.stat_rej += 1
            if raw is not None:
                prev_phi = raw
            v_ff = self.trk.update(o.t, raw)
            tgt = raw if raw is not None else self.trk.predict(o.t)
            pred = raw is None and tgt is not None
            if pred:
                self.stat_pred += 1

            zone_ok = o.present and o.zlen > 25 and tgt is not None
            if zone_ok:
                if raw is not None:
                    miss = 0
                # 瞄准点 = 鱼 + 提前量；期望速度 = 鱼速(前馈) + 比例修正
                aim = tgt + (v_ff * self.lead if self.feedforward else 0.0)
                e = aim - o.zc
                base = v_ff if self.feedforward else 0.0
                v = max(V_LO, min(V_HI, base + self.kp * e))
                self.acc += (v - REL_V) / (HOLD_V - REL_V)
                if self.acc >= 1.0:
                    self.acc -= 1.0
                    want = True
                else:
                    want = False
                if want:
                    self.press()
                else:
                    self.release()
                if raw is not None:
                    half = max(o.zlen / 2.0, 1.0)
                    self.stat_n += 1
                    self.stat_abs_e += abs(o.fish - o.zc)
                    self.stat_lag += (o.fish - o.zc)
                    self.stat_depth += max(0.0, 1.0 - abs(o.fish - o.zc) / half)
            elif o.present:
                # 真的找不到鱼（连外推都过期了）：保持当前动作，连着好几帧才松开，
                # 免得「按着不动」把蓝条顶死在某一端。
                miss += 1
                if miss >= 5:
                    self.release()

            if o.present:
                if o.prog > best + 0.02:
                    best, best_t = o.prog, time.time() - t0
                full = full + 1 if o.prog >= arc.PROG_FULL else 0

            if verbose:
                self.log("  %5.2fs zone=%3.0f~%3.0f zc=%3.0f prog=%4.1f%% fish=%s e=%s v=%s %s%s%s" % (
                    time.time() - t0, o.zone[0], o.zone[1], o.zc, o.prog * 100,
                    ("%3.0f" % o.fish) if (o.fish is not None and not pred and raw is not None) else " --",
                    ("%+4.0f" % (tgt - o.zc)) if zone_ok else "  --",
                    ("%+4.0f" % v_ff) if zone_ok else "  --",
                    "HOLD" if self.down else "reel",
                    " PRED" if pred else "",
                    (" FULL" if full >= 2 else "") + (" IN" if o.covered else "")))

            if o.dim:
                at.result = "dialog"
                break
            if not o.present:
                gone += 1
                if gone >= 3:
                    at.result = "gone"
                    break
                continue
            gone = 0
            # 进度长时间没有推进，说明卡住了（鱼一直罩不住），放弃重来
            if time.time() - t0 - best_t > 30.0:
                at.result = "stall"
                break
        self.release()
        if not at.result:
            at.result = "timeout"
        return at

    def finish(self, wait: float = 4.0) -> str:
        """等结算弹窗出现，并把弹窗截下来存盘。返回 'caught'/'escaped'/'clear'。"""
        t0 = time.time()
        dark = 0
        while time.time() - t0 < wait:
            img = self.grab()
            if dialog_open(img):
                dark += 1
                if dark >= 2:
                    # 弹窗是淡入的：等它画完再判、再存盘（首帧光晕/文字可能还没出来，
                    # v1.2.4 在侠客渔场就吃过这个亏）。弹窗不会自己消失，等得起。
                    t_settle = time.time()
                    while time.time() - t_settle < 0.45:
                        time.sleep(0.1)
                        img2 = self.grab()
                        if dialog_open(img2):
                            img = img2
                    if self.dialog_dir is not None:
                        self.dialog_dir.mkdir(parents=True, exist_ok=True)
                        img.save(self.dialog_dir / f"d{self.dialog_n:03d}.png")
                        self.dialog_n += 1
                    return classify_dialog(img)
            time.sleep(0.1)
        return "clear"

    def dismiss(self, tries: int = 5) -> int:
        n = 0
        for _ in range(tries):
            img = self.grab()
            if not dialog_open(img):
                return n
            self.click(*self.lay["dialog_click"])
            n += 1
            time.sleep(0.55)
        return n

    # ---------------------------------------------------------------- 结算窗
    def handle_catch(self, verbose: bool = True) -> tuple[float | None, str]:
        """结算窗还开着：读长度和颜色，决定「直接卖掉」还是「留进鱼箱」。

        返回 (长度, 动作)，动作 = 'sold' / 'kept' / 'unknown'。
        卖：点青绿色的「原价出售」（新纪录时它左边那个，右边橙色的「前往鱼塘」别碰）。
        留：点面板外面的暗区关掉，鱼就进鱼箱。
        """
        val = None
        text = ""
        tier = None
        cinfo: dict = {}
        # 弹窗是淡入的，第一帧可能还没把字/颜色画全。所以多读几帧，
        # 读到「同一个数两次」才采信——只读一帧时，淡入中途的半行字会读成别的长度。
        reads: list[float] = []
        last_img = None
        for _ in range(5):
            img = self.grab()
            last_img = img
            if not dialog_open(img):
                break
            v, t, _ = length.read_length_detail(img)
            if t:
                text = t
            if v is not None:
                reads.append(v)
            if tier is None:
                tier, cinfo = color.read_color(img)
            # 要「连续三帧同一个数」才提前收工。只要求两帧的话，淡入时连着两帧
            # 都只画出半行字（比如 `62.0` 只画到 `6`）就会被当成稳定值采信。
            if (len(reads) >= 3 and abs(reads[-1] - reads[-2]) <= 0.05
                    and abs(reads[-2] - reads[-3]) <= 0.05):
                break
            time.sleep(0.35)
        val = vote_length(reads)
        if verbose and len(set(reads)) > 1:
            self.log("  长度读数不一致 %s，取 %s" % (
                "/".join("%.1f" % v for v in reads), "?" if val is None else "%.1f" % val))

        want_sell, why = decide(self.mode, val, tier, self.sell_colors, self.min_len)

        if verbose:
            self.log("  结算: 长度 %s · 颜色 %s  %s → %s" % (
                ("%.1fcm" % val) if val is not None else "?(%s)" % (text or "读不到"),
                color.describe(tier, cinfo) if tier else "?",
                why, "直接卖掉" if want_sell else "留进鱼箱"))

        if not want_sell:
            # 大赛/活动结算窗没有「原价出售」，鱼也不会进鱼箱；关掉就是。
            # 这里只是把动作标对，免得日志里说「留进鱼箱」误导人。
            # 弹窗淡入时按钮可能还没画出来，隔半秒再看一帧确认。
            no_btn = last_img is not None and length.find_sell_btn(last_img) is None
            if no_btn:
                time.sleep(0.4)
                img = self.grab()
                no_btn = dialog_open(img) and length.find_sell_btn(img) is None
            if no_btn:
                self.log("  结算窗没有「原价出售」（大赛/活动奖励），直接关掉")
                self.dismiss()
                return val, "scored"
            self.dismiss()
            return val, "kept"

        t0 = time.time()
        blind = 0
        while time.time() - t0 < SELL_WAIT_MAX:
            img = self.grab()
            if not dialog_open(img):
                ok = main_screen(img)
                if ok:
                    return val, "sold"
                self.log("  !! 弹窗关掉了，但画面不像钓鱼主界面，先收手（请看一眼游戏）")
                return val, "unknown"
            btn = length.find_sell_btn(img)
            if btn is not None:
                self.click(*btn)
            elif time.time() - t0 > 1.2 and blind < len(self.lay["blind_btn"]):
                # 按钮被公告横幅盖住了：按坐标盲点，点完看弹窗关没关
                self.click(*self.lay["blind_btn"][blind])
                blind += 1
            elif time.time() - t0 >= NO_SELL_GIVEUP:
                # 大赛/活动结算窗只有「积分+N」「额外奖励」「点击任意区域关闭」，
                # 没有可点的出售按钮。等下去只是空耗，直接关掉继续下一竿。
                self.log("  这个结算窗没有「原价出售」（大赛/活动奖励），直接关掉")
                self.dismiss()
                return val, "scored"
            time.sleep(0.5)
        self.log("  !! 一直没找到「原价出售」，只好关掉（这条留在鱼箱里）")
        self.dismiss()
        return val, "unknown"

    # ---------------------------------------------------------------- 跟踪质量
    def track_stats(self) -> str:
        """这一轮遛鱼「跟得准不准」的汇总，用来对比控制器的效果。"""
        if not self.stat_n:
            return "跟踪统计: 无有效帧"
        return ("跟踪统计: n=%d 平均|误差|=%.1f° 平均滞后=%+.1f° 平均深度=%.2f"
                " 丢帧%d 外推%d 遮挡捞回%d"
                % (self.stat_n, self.stat_abs_e / self.stat_n,
                   self.stat_lag / self.stat_n, self.stat_depth / self.stat_n,
                   self.stat_rej, self.stat_pred, self.stat_occl))

    def timing_stats(self) -> str:
        """循环耗时统计：帧间隔 + 各阶段耗时，看清是不是机器被占满拖慢的。"""
        if not self.t_gap:
            return "耗时统计: 无"

        def pc(a: list[float], p: float) -> float:
            return float(np.percentile(a, p)) if a else 0.0

        med = pc(self.t_gap, 50)
        return ("耗时统计: 帧间隔 中位 %.0f / p90 %.0f / 最大 %.0f ms（%.1f fps）"
                "  | 抓图 %.0f 分析 %.0f 找鱼 %.0f ms（中位）"
                % (med, pc(self.t_gap, 90), max(self.t_gap),
                   1000.0 / max(med, 0.01),
                   pc(self.t_grab, 50), pc(self.t_ana, 50), pc(self.t_find, 50)))

    def reset_stats(self) -> None:
        self.stat_n = 0
        self.stat_abs_e = 0.0
        self.stat_depth = 0.0
        self.stat_lag = 0.0
        self.stat_rej = 0
        self.stat_pred = 0
        self.stat_occl = 0

    def run_once(self, n: int = 0, verbose: bool = True) -> Attempt:
        self.settle_dialogs()
        self.trk.reset()
        self.sync_up()
        self.box_full = False      # 一竿一次；补抛那一次也可能看到，所以别在 wait 里清
        if verbose:
            self.log(f"--- 第 {n} 次 ---")
        o0, img0 = self.observe()
        if not o0.present and not main_screen(img0):
            # 既没有轨道、也不是钓鱼主界面 —— 大概是点到公告/活动页去了。
            # 这时候抛竿只会把状态弄得更乱，停下来让人看一眼。
            if verbose:
                self.log("  !! 现在不在钓鱼界面（可能点到别的页面了），这一轮跳过")
            return Attempt(n=n, result="stuck")
        if o0.present:
            # 上一竿没打完就退出来了，小游戏还在，直接接着打
            if verbose:
                self.log("  小游戏还在，直接接管")
        else:
            o = None
            for attempt in range(2):
                self.cast()
                if verbose:
                    self.log("  抛竿 %.2fs（力度 %d/10）%s" % (
                        self.cast_secs, self.cast_level, "（补抛）" if attempt else ""))
                o = self.wait_minigame(
                    grace=CAST_GRACE,
                    timeout=WAIT_MINIGAME if attempt == 0 else WAIT_RETRY)
                if self._stopping():
                    at = Attempt(n=n, result="stopped")
                    self.release()
                    return at
                if o is not None:
                    break
                # 没等到轨道：可能这一竿的点击被吞了，也可能等着的时候冒出弹窗
                # （鱼箱满 / 没饵 / 公告）。弹窗先关掉，再补抛一竿确认。
                if self.wait_dim:
                    self.dismiss()
                if attempt:
                    break
                if not main_screen(self.grab()):
                    break
                if verbose:
                    self.log("  没等到轨道，补抛一竿再看")
                time.sleep(0.4)
            if o is None:
                at = Attempt(n=n, result="no-minigame", box_full=self.box_full)
                self.release()
                if verbose:
                    if self.box_full:
                        self.log("  鱼箱满了（画面飘过「鱼箱空间不足」）")
                    else:
                        self.log("  没等到轨道（可能没饵 / 咬钩太慢）")
                self.dismiss()
                return at
            if verbose:
                self.log(f"  轨道出现: zone={o.zone[0]:.0f}~{o.zone[1]:.0f} prog={o.prog*100:.0f}%")
        at = Attempt(n=n)
        t_round = time.time()
        for _ in range(4):
            if self._stopping():
                at.result = "stopped"
                break
            a = self.fight(max_secs=self.max_secs, verbose=verbose)
            at.samples.extend(a.samples)
            at.result = a.result
            if a.result not in ("gone", "stall", "timeout"):
                break
            if time.time() - t_round > 60.0:
                break                 # 一竿耗太久就不恋战了
            # 轨道可能只是「这条跑了 / 卡住了」的短暂空档，小游戏本身还在。
            # 等一下再看，还在就接着打，不要白白浪费一竿。
            back = False
            for _ in range(6):
                o = self.observe()[0]
                if o.dim:
                    break            # 出结算弹窗了，走正常流程
                if o.present:
                    back = True
                    break
                time.sleep(0.25)
            if not back:
                break
            if verbose:
                self.log(f"  轨道又出现了（{a.result}），接着打")
        res = self.finish()
        if res != "clear":
            at.result = res
        elif at.result in ("gone", "timeout", "dialog", "stall"):
            at.result = "gone"
        if res == "caught":
            at.length, at.action = self.handle_catch(verbose)
        else:
            self.dismiss()
        if verbose:
            extra = ""
            if at.length is not None:
                extra = "  长度 %.1fcm %s" % (at.length, at.action)
            self.log(f"  结果: {at.result}{extra}")
        if self.on_event:
            self.on_event({"n": n, "result": at.result, "length": at.length,
                           "action": at.action, "fps": self.fps(),
                           "stats": self.track_stats(),
                           "cast_secs": self.cast_secs,
                           "cast_level": self.cast_level})
        return at
