"""最小验证：被游戏抢走前台以后，怎样把「用户窗口」夺回来。

试 3 种办法：SwitchToThisWindow / Tk focus_force / AttachThreadInput+SetForegroundWindow。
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
from mjd import hook, win  # noqa: E402

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.SwitchToThisWindow.argtypes = [wt.HWND, wt.BOOL]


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


def attach_setfg(hwnd: int) -> None:
    f = fg()
    cur = int(kernel32.GetCurrentThreadId())
    tid = int(user32.GetWindowThreadProcessId(wt.HWND(f), None))
    attached = False
    if tid and tid != cur:
        attached = bool(user32.AttachThreadInput(cur, tid, True))
    try:
        user32.SetForegroundWindow(wt.HWND(hwnd))
        user32.BringWindowToTop(wt.HWND(hwnd))
        user32.SetActiveWindow(wt.HWND(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur, tid, False)


def main() -> int:
    w = win.find_window("墨迹大侠")
    if not w:
        print("no game")
        return 2
    game = int(w.hwnd)
    pi = win.PostInput(w)
    root = tk.Tk()
    root.title("takeback-user-window")
    root.geometry("380x260+40+120")
    tk.Label(root, text="user window", font=("Segoe UI", 12)).pack(expand=True)
    root.update()
    hwnd = int(root.winfo_id())
    while user32.GetParent(wt.HWND(hwnd)):
        hwnd = int(user32.GetParent(wt.HWND(hwnd)))

    sx, sy = win.image_to_screen(w, *hook.DIAL)
    cx, cy = win._client_pt(pi.hwnd, sx, sy)
    lp = win._make_lparam(cx, cy)

    def steal() -> None:
        win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lp)
        time.sleep(0.3)

    def report(tag: str) -> None:
        print("%-34s fg=%s" % (tag, name(fg())), flush=True)

    report("start")
    steal()
    report("after game move")

    user32.SwitchToThisWindow(wt.HWND(hwnd), True)
    time.sleep(0.2)
    root.update()
    report("SwitchToThisWindow")
    if fg() == game:
        root.focus_force()
        root.update()
        time.sleep(0.2)
        report("Tk focus_force")
    if fg() == game:
        attach_setfg(hwnd)
        time.sleep(0.2)
        report("AttachThreadInput+SetForegroundWindow")

    print("\n现在再发一次游戏鼠标消息，看还会不会被抢：", flush=True)
    for i in range(3):
        win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lp)
        time.sleep(0.25)
        report("move #%d" % i)
        if fg() == game:
            user32.SwitchToThisWindow(wt.HWND(hwnd), True)
            time.sleep(0.15)
            report("  switch back")

    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
