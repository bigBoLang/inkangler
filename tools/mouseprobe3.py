"""试两种「不让游戏抢前台」的办法：

  1) 临时给游戏顶层窗口加 WS_EX_NOACTIVATE（点它也不会跑到前台）；
  2) 给游戏窗口补一条 WM_ACTIVATE(WA_ACTIVE)，骗它「你已经是活动窗口了」。

每种都先把自己的控制台切回前台，再发鼠标消息，看前台有没有被抢走。
测完一定会把窗口样式还原。

    python tools/mouseprobe3.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mjd import hook, win  # noqa: E402

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000

user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]


def fg() -> int:
    return int(user32.GetForegroundWindow())


def console() -> int:
    return int(kernel32.GetConsoleWindow())


def name(hwnd: int) -> str:
    if not hwnd:
        return "-"
    n = user32.GetWindowTextLengthW(wt.HWND(hwnd))
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(wt.HWND(hwnd), buf, n + 1)
    cls = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(wt.HWND(hwnd), cls, 128)
    return "%s[%s]" % (buf.value.encode("ascii", "replace").decode(), cls.value)


def pull_foreground(hwnd: int) -> bool:
    f = fg()
    if f == hwnd:
        return True
    cur = int(kernel32.GetCurrentThreadId())
    tid = int(user32.GetWindowThreadProcessId(wt.HWND(f), None))
    attached = False
    if tid and tid != cur:
        attached = bool(user32.AttachThreadInput(cur, tid, True))
    try:
        user32.BringWindowToTop(wt.HWND(hwnd))
        user32.SetForegroundWindow(wt.HWND(hwnd))
        user32.SetFocus(wt.HWND(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur, tid, False)
    time.sleep(0.12)
    return fg() == hwnd


def watch(seconds: float = 0.6) -> tuple[bool, float]:
    t0 = time.time()
    while time.time() - t0 < seconds:
        if fg() == game:
            return True, time.time() - t0
        time.sleep(0.005)
    return False, -1.0


def exstyle(hwnd: int) -> int:
    return int(user32.GetWindowLongPtrW(wt.HWND(hwnd), GWL_EXSTYLE))


def set_exstyle(hwnd: int, value: int) -> bool:
    user32.SetWindowLongPtrW(wt.HWND(hwnd), GWL_EXSTYLE, value)
    ok = (exstyle(hwnd) & 0xFFFFFFFF) == (value & 0xFFFFFFFF)
    if not ok:
        print("    SetWindowLongPtr failed: wanted 0x%08X got 0x%08X"
              % (value & 0xFFFFFFFF, exstyle(hwnd) & 0xFFFFFFFF), flush=True)
    return ok


def post(hwnd: int, msg: int, wp: int, lp: int) -> None:
    win.post_message(hwnd, msg, wp, lp)


def main() -> int:
    global game
    w = win.find_window("墨迹大侠")
    if not w:
        print("game window not found")
        return 2
    reason = win.input_blocked(w)
    if reason:
        print("input blocked (need admin):", reason)
        return 3
    pi = win.PostInput(w)
    game = int(w.hwnd)
    print("game=0x%08X exstyle=0x%08X" % (game, exstyle(game)), flush=True)

    im = win.grab_window(w)
    if hook.dialog_open(im):
        print("dismiss dialog")
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    sx, sy = win.image_to_screen(w, *hook.DIAL)
    cx, cy = win._client_pt(pi.hwnd, sx, sy)
    lp = win._make_lparam(cx, cy)

    # ---- 0) 基线：普通鼠标消息会抢前台
    print("\n== baseline: WM_MOUSEMOVE (expect fg stolen) ==", flush=True)
    print("  reset ->", pull_foreground(console()), name(fg()), flush=True)
    post(pi.hwnd, win.WM_MOUSEMOVE, 0, lp)
    print("  fg_game=%.3f" % watch()[1], name(fg()), flush=True)

    # ---- 1) WS_EX_NOACTIVATE
    old = exstyle(game)
    print("\n== WS_EX_NOACTIVATE ==", flush=True)
    try:
        ok = set_exstyle(game, old | WS_EX_NOACTIVATE)
        print("  set style=%s now=0x%08X (noactivate=%d)"
              % (ok, exstyle(game), bool(exstyle(game) & WS_EX_NOACTIVATE)), flush=True)
        for label, msg, wp in (
            ("move", win.WM_MOUSEMOVE, 0),
            ("down", win.WM_LBUTTONDOWN, win.MK_LBUTTON),
            ("drag", win.WM_MOUSEMOVE, win.MK_LBUTTON),
            ("up", win.WM_LBUTTONUP, 0),
        ):
            pull_foreground(console())
            post(pi.hwnd, msg, wp, lp)
            hit, dt = watch(0.5)
            print("  %-5s fg_game=%-5s dt=%.3f fg=%s" % (label, hit, dt, name(fg())), flush=True)
        # 顺便看看捕获还在不在（不在的话用户点别处不会被吞）
        time.sleep(0.2)
    finally:
        set_exstyle(game, old)
        print("  restored exstyle=0x%08X" % exstyle(game), flush=True)
    post(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
    time.sleep(0.2)

    print("\n  after restore, move again:", flush=True)
    pull_foreground(console())
    post(pi.hwnd, win.WM_MOUSEMOVE, 0, lp)
    hit, dt = watch(0.6)
    print("  fg_game=%-5s fg=%s" % (hit, name(fg())), flush=True)

    # ---- 2) 伪造 WM_ACTIVATE
    print("\n== fake WM_ACTIVATE(WA_ACTIVE) ==", flush=True)
    pull_foreground(console())
    post(game, 0x0006, 1, 0)          # WM_ACTIVATE, WA_ACTIVE, lParam=0
    time.sleep(0.15)
    print("  after WM_ACTIVATE: fg=%s" % name(fg()), flush=True)
    post(pi.hwnd, win.WM_MOUSEMOVE, 0, lp)
    hit, dt = watch(0.6)
    print("  move fg_game=%-5s dt=%.3f fg=%s" % (hit, dt, name(fg())), flush=True)
    pull_foreground(console())
    post(game, 0x0006, 1, 0)
    time.sleep(0.05)
    post(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lp)
    hit, dt = watch(0.6)
    print("  down fg_game=%-5s dt=%.3f fg=%s" % (hit, dt, name(fg())), flush=True)
    post(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
    time.sleep(0.2)

    print("\n== done ==", flush=True)
    print("final exstyle=0x%08X fg=%s" % (exstyle(game), name(fg())), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
