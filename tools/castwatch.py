"""单竿高频观察：抛一竿，然后每 0.1s 记录轨道状态并存帧。

用来查「抛竿后一直没识别到小游戏、最后蹦出『鱼溜走了』」这种情况：
到底小游戏有没有出现、arc 为什么没认出来。

用法（管理员）：
    python tools/castwatch.py            # 抛一竿，观察 15 秒
    python tools/castwatch.py --secs 20
    python tools/castwatch.py --no-cast  # 只观察当前画面
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from mjd import arc, hook, win  # noqa: E402

OUT = ROOT / "_t" / "castwatch"


def log(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=15.0)
    ap.add_argument("--no-cast", action="store_true")
    ap.add_argument("--cast-secs", type=float, default=hook.CAST_MAX)
    a = ap.parse_args()

    w = win.find_window("墨迹大侠")
    if not w:
        log("找不到「墨迹大侠」窗口")
        return 2
    reason = win.input_blocked(w)
    if reason:
        log("输入被系统拦截（需要管理员权限）：")
        log(reason)
        return 3

    pi = win.PostInput(w)
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.png"):
        old.unlink()

    grab = lambda: win.grab_window(w)  # noqa: E731

    im = grab()
    if hook.dialog_open(im):
        log("当前有弹窗，先关掉")
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(grab()):
                break
        im = grab()

    if not a.no_cast:
        log(f"抛竿：按住 {hook.DIAL} {a.cast_secs:.2f}s")
        pi.down(*hook.DIAL)
        time.sleep(a.cast_secs)
        pi.up(*hook.DIAL)

    t0 = time.time()
    n = 0
    was = None
    while time.time() - t0 < a.secs:
        im = grab()
        el = time.time() - t0
        st = arc.analyze(im)
        dark = hook.dark_frac(im)
        line = (f"t={el:5.2f}s present={int(st.present)} "
                f"zone={st.zone_span[0]:6.1f}~{st.zone_span[1]:6.1f} "
                f"prog={st.prog_frac * 100:5.1f}% navy={st.navy_span[0]:.0f}~{st.navy_span[1]:.0f} "
                f"bright={hook.brightness(im):5.1f} dark={dark:.2f} "
                f"main={int(hook.main_screen(im))} dialog={int(hook.dialog_open(im))}")
        log(line)
        # 状态变化必存，另外固定每 5 帧存一张
        if st.present != was or n % 5 == 0:
            im.save(OUT / f"f{n:03d}_t{el:05.2f}.png")
            was = st.present
        n += 1
        time.sleep(0.1)

    log(f"帧已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
