"""干净版实验：游戏被真正切到后台以后，鼠标消息会不会把它顶回前台？

关键点：先用 SwitchToThisWindow 让游戏真正激活一次，再切回用户窗口，
这样游戏会收到 WM_ACTIVATE(WA_INACTIVE)，内部状态是「非活动」。
然后分别测：
  1) 直接发 WM_MOUSEMOVE / WM_LBUTTONDOWN  （预期：抢前台）
  2) 先补一条 WM_ACTIVATE(WA_ACTIVE) 再发  （看能不能骗过去）
  3) 再次真实地切后台，确认第 2 步不是偶然

    python tools/focusprobe2.py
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


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("flags", wt.DWORD),
        ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND), ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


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


def gti(hwnd: int):
    tid = int(user32.GetWindowThreadProcessId(wt.HWND(hwnd), None))
    g = GUITHREADINFO()
    g.cbSize = ctypes.sizeof(g)
    if not user32.GetGUIThreadInfo(tid, ctypes.byref(g)):
        return None
    return g


def info(tag: str, game: int) -> None:
    g = gti(game)
    print("%-30s fg=%-28s active=%s focus=%s cap=%s"
          % (tag, name(fg()),
             name(int(g.hwndActive or 0)) if g else "?",
             name(int(g.hwndFocus or 0)) if g else "?",
             name(int(g.hwndCapture or 0)) if g else "?"), flush=True)


def bring(hwnd: int) -> None:
    user32.SwitchToThisWindow(wt.HWND(hwnd), True)
    time.sleep(0.3)


def main() -> int:
    w = win.find_window("墨迹大侠")
    if not w:
        print("no game")
        return 2
    game = int(w.hwnd)
    pi = win.PostInput(w)

    root = tk.Tk()
    root.title("focusprobe2-user-window")
    root.geometry("380x260+40+120")
    tk.Label(root, text="user window", font=("Segoe UI", 12)).pack(expand=True)
    root.update()
    hwnd = int(root.winfo_id())
    while user32.GetParent(wt.HWND(hwnd)):
        hwnd = int(user32.GetParent(wt.HWND(hwnd)))

    sx, sy = win.image_to_screen(w, *hook.DIAL)
    cx, cy = win._client_pt(pi.hwnd, sx, sy)
    lp = win._make_lparam(cx, cy)

    im = win.grab_window(w)
    if hook.dialog_open(im):
        print("dismiss dialog", flush=True)
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    print("game=0x%08X user=0x%08X" % (game, hwnd), flush=True)

    def steal_test(tag: str, pre_activate: bool = False, msg: int = win.WM_MOUSEMOVE,
                   wp: int = 0) -> bool:
        bring(game)
        bring(hwnd)
        info("  before " + tag, game)
        if pre_activate:
            win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
            time.sleep(0.02)
        win.post_message(pi.hwnd, msg, wp, lp)
        t0 = time.time()
        hit = False
        while time.time() - t0 < 0.7:
            root.update()
            if fg() == game:
                hit = True
                break
            time.sleep(0.005)
        info("  after  " + tag + (" STOLEN" if hit else " ok"), game)
        return hit

    for i in range(3):
        print("\n--- round %d ---" % i, flush=True)
        steal_test("plain move")
        if fg() == game:
            bring(hwnd)
        steal_test("plain down", msg=win.WM_LBUTTONDOWN, wp=win.MK_LBUTTON)
        win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
        time.sleep(0.1)
        if fg() == game:
            bring(hwnd)
        steal_test("fake-activate move", pre_activate=True)
        if fg() == game:
            bring(hwnd)
        steal_test("fake-activate down", pre_activate=True,
                   msg=win.WM_LBUTTONDOWN, wp=win.MK_LBUTTON)
        win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
        time.sleep(0.1)
        if fg() == game:
            bring(hwnd)

    print("\n== final ==", flush=True)
    info("state", game)
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
