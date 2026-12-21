"""把前台还给“用户窗口”到底靠不靠谱 + 鼠标消息会不会抢前台。

先解决测量工具本身：用 AttachThreadInput 抢回自己的 Tk 窗口，看成功率。
再把游戏真正切到后台，然后分别用「裸消息」和「先补 WM_ACTIVATE」测。

    python tools/focusprobe3.py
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

WM_ACTIVATE = 0x0006
WA_ACTIVE = 1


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


def pull(hwnd: int) -> tuple[bool, bool]:
    f = fg()
    if f == hwnd:
        return True, False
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
    return fg() == hwnd, attached


def main() -> int:
    w = win.find_window("墨迹大侠")
    if not w:
        print("no game")
        return 2
    game = int(w.hwnd)
    pi = win.PostInput(w)

    root = tk.Tk()
    root.title("focusprobe3-user")
    root.geometry("380x260+40+120")
    tk.Label(root, text="user window", font=("Segoe UI", 12)).pack(expand=True)
    root.update()
    hwnd = int(root.winfo_id())
    while user32.GetParent(wt.HWND(hwnd)):
        hwnd = int(user32.GetParent(wt.HWND(hwnd)))

    im = win.grab_window(w)
    if hook.dialog_open(im):
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    sx, sy = win.image_to_screen(w, *hook.DIAL)
    cx, cy = win._client_pt(pi.hwnd, sx, sy)
    lp = win._make_lparam(cx, cy)

    print("game=0x%08X user=0x%08X fg=%s" % (game, hwnd, name(fg())), flush=True)

    print("\n== pull-back reliability (game must be fg first) ==", flush=True)
    for i in range(4):
        user32.SwitchToThisWindow(wt.HWND(game), True)
        time.sleep(0.25)
        ok, att = pull(hwnd)
        print("  try %d: game fg -> pull user: ok=%-5s attached=%-5s fg=%s"
              % (i, ok, att, name(fg())), flush=True)

    print("\n== steal matrix ==", flush=True)

    def fresh_user_fg() -> bool:
        user32.SwitchToThisWindow(wt.HWND(game), True)
        time.sleep(0.25)
        ok, _ = pull(hwnd)
        return ok

    def case(label: str, pre_act: bool, msg: int, wp: int) -> None:
        if not fresh_user_fg():
            print("  %-40s SKIP (cannot put user window in front)" % label, flush=True)
            return
        if pre_act:
            win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
            time.sleep(0.02)
        win.post_message(pi.hwnd, msg, wp, lp)
        t0 = time.time()
        stolen = False
        while time.time() - t0 < 0.8:
            root.update()
            if fg() == game:
                stolen = True
                break
            time.sleep(0.005)
        print("  %-40s stolen=%-5s dt=%6.3f" % (label, stolen, time.time() - t0), flush=True)

    for r in range(2):
        print("  -- round %d" % r, flush=True)
        case("plain move", False, win.WM_MOUSEMOVE, 0)
        case("plain down", False, win.WM_LBUTTONDOWN, win.MK_LBUTTON)
        win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
        time.sleep(0.1)
        case("WM_ACTIVATE + move", True, win.WM_MOUSEMOVE, 0)
        case("WM_ACTIVATE + down", True, win.WM_LBUTTONDOWN, win.MK_LBUTTON)
        win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
        time.sleep(0.1)

    print("\n== after the matrix: does it still hold? ==", flush=True)
    for i in range(3):
        if not fresh_user_fg():
            print("  skip", flush=True)
            break
        win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
        win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lp)
        time.sleep(0.4)
        print("  %d fg=%s" % (i, name(fg())), flush=True)

    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
