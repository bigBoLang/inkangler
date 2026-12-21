"""测「游戏窗口被挡住 / 不是前台」时画面还在不在动。

Chrome 有遮挡检测：窗口被完全盖住时会停止渲染，PrintWindow 抓到的就是旧画面。
如果真是这样，机器人就没法在用户全屏干活时工作，需要提前知道。

    python tools/occlusionprobe.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from mjd import hook, win  # noqa: E402

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]

WM_ACTIVATE = 0x0006
WA_ACTIVE = 1
OUT = ROOT / "_t" / "occl"


def fg() -> int:
    return int(user32.GetForegroundWindow())


def name(hwnd: int) -> str:
    if not hwnd:
        return "-"
    n = user32.GetWindowTextLengthW(wt.HWND(hwnd))
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(wt.HWND(hwnd), buf, n + 1)
    cls = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(wt.HWND(hwnd), cls, 128)
    return "%s[%s]" % (buf.value.encode("ascii", "replace").decode() or "?", cls.value)


def pull(hwnd: int) -> bool:
    f = fg()
    if f == hwnd:
        return True
    cur = int(kernel32.GetCurrentThreadId())
    tid = int(user32.GetWindowThreadProcessId(wt.HWND(f), None))
    attached = False
    if tid and tid != cur:
        attached = bool(user32.AttachThreadInput(cur, tid, True))
    try:
        user32.SetForegroundWindow(wt.HWND(hwnd))
        user32.BringWindowToTop(wt.HWND(hwnd))
        user32.SetActiveWindow(wt.HWND(hwnd))
        user32.SetFocus(wt.HWND(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur, tid, False)
    time.sleep(0.15)
    return fg() == hwnd


def diff(a: Image.Image, b: Image.Image) -> float:
    x = np.asarray(a.convert("L"), dtype=np.int16)
    y = np.asarray(b.convert("L"), dtype=np.int16)
    if x.shape != y.shape:
        return -1.0
    return float(np.mean(np.abs(x - y)))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    w = win.find_window("墨迹大侠")
    if not w:
        print("no game")
        return 2
    game = int(w.hwnd)
    pi = win.PostInput(w)
    print("game frame=%s" % (w.frame,), flush=True)

    im = win.grab_window(w)
    if hook.dialog_open(im):
        print("dismiss dialog", flush=True)
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    root = tk.Tk()
    root.title("occlusionprobe-cover")
    root.geometry("300x200+20+80")
    tk.Label(root, text="cover window", font=("Segoe UI", 12)).pack(expand=True)
    root.update()
    hwnd = int(root.winfo_id())
    while user32.GetParent(wt.HWND(hwnd)):
        hwnd = int(user32.GetParent(wt.HWND(hwnd)))

    def measure(tag: str, seconds: float = 2.0) -> None:
        a = win.grab_window(w)
        time.sleep(seconds)
        b = win.grab_window(w)
        d = diff(a, b)
        a.save(OUT / (tag + "_0.png"))
        b.save(OUT / (tag + "_1.png"))
        print("  %-28s fg=%-26s diff=%.3f" % (tag, name(fg()), d), flush=True)

    print("\n== 1. visible, game foreground ==", flush=True)
    user32.SwitchToThisWindow(wt.HWND(game), True)
    time.sleep(0.4)
    measure("visible_fg")

    print("\n== 2. visible, small user window foreground ==", flush=True)
    user32.SetWindowPos(wt.HWND(hwnd), wt.HWND_BOTTOM, 10, 60, 300, 200, 0x0040)
    pull(hwnd)
    # 骗它“你还是活动窗口”，模拟最终方案
    win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
    win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, 0)
    print("  fg now:", name(fg()), flush=True)
    measure("visible_bg")

    print("\n== 3. fully covered by a normal window on top ==", flush=True)
    fr = w.frame
    user32.SetWindowPos(wt.HWND(hwnd), 0, fr[0] - 10, fr[1] - 10,
                        fr[2] - fr[0] + 20, fr[3] - fr[1] + 20, 0x0040)
    pull(hwnd)
    win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
    win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, 0)
    time.sleep(0.5)
    print("  fg now:", name(fg()), flush=True)
    measure("covered", 2.0)

    print("\n== 4. covered, game pulled back to foreground (topmost cover) ==", flush=True)
    user32.SetWindowPos(wt.HWND(hwnd), wt.HWND_TOPMOST, fr[0] - 10, fr[1] - 10,
                        fr[2] - fr[0] + 20, fr[3] - fr[1] + 20, 0x0040)
    user32.SwitchToThisWindow(wt.HWND(game), True)
    time.sleep(0.5)
    print("  fg now:", name(fg()), flush=True)
    measure("covered_fg", 2.0)

    print("\n== 5. uncover, game background again ==", flush=True)
    user32.SetWindowPos(wt.HWND(hwnd), wt.HWND_BOTTOM, 10, 60, 300, 200, 0x0040)
    pull(hwnd)
    win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
    win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, 0)
    time.sleep(0.4)
    print("  fg now:", name(fg()), flush=True)
    measure("visible_bg2")

    print("\n== done; frames in _t/occl ==", flush=True)
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
