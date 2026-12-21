"""弄清「游戏窗口怎么会自己跑到前台」：分别试 SetFocus / SetCapture / 各种消息。

每条测试前都先把自己的控制台窗口切回前台，然后做一件事，再采样前台窗口。

    python tools/mouseprobe2.py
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
    """把自己的窗口拉回前台（背景进程要用 AttachThreadInput 才有权限）。"""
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
    time.sleep(0.15)
    return fg() == hwnd


def watch(seconds: float = 0.6) -> tuple[bool, float]:
    """返回 (是否变成游戏前台, 用了多久)。"""
    g = game
    t0 = time.time()
    while time.time() - t0 < seconds:
        if fg() == g:
            return True, time.time() - t0
        time.sleep(0.005)
    return False, -1.0


def reset(tag: str) -> None:
    ok = pull_foreground(console())
    print("  [reset] console foreground=%s (%s)" % (ok, name(fg())), flush=True)


def run_case(tag: str, action, seconds: float = 0.8) -> None:
    reset(tag)
    action()
    hit, dt = watch(seconds)
    print("  %-42s fg_game=%-5s dt=%.3fs  now=%s" % (tag, hit, dt, name(fg())), flush=True)


def with_thread(tid: int, fn):
    cur = int(kernel32.GetCurrentThreadId())
    attached = bool(user32.AttachThreadInput(cur, tid, True))
    try:
        return fn()
    finally:
        if attached:
            user32.AttachThreadInput(cur, tid, False)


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
    tid = int(user32.GetWindowThreadProcessId(wt.HWND(game), None))
    print("game=0x%08X %s tid=%d console=0x%08X %s"
          % (game, name(game), tid, console(), name(console())), flush=True)

    im = win.grab_window(w)
    if hook.dialog_open(im):
        print("dismiss dialog")
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    x, y = hook.DIAL
    sx, sy = win.image_to_screen(w, x, y)
    cx, cy = win._client_pt(pi.hwnd, sx, sy)
    lp = win._make_lparam(cx, cy)

    print("\n== A: SetFocus(game child) from game thread ==", flush=True)
    run_case("AttachThreadInput + SetFocus(widget)", lambda: with_thread(tid, lambda: user32.SetFocus(wt.HWND(pi.hwnd))))

    print("\n== B: SetCapture(game top) from game thread ==", flush=True)
    run_case("AttachThreadInput + SetCapture(top)",
             lambda: with_thread(tid, lambda: user32.SetCapture(wt.HWND(game))))
    with_thread(tid, lambda: user32.ReleaseCapture())

    print("\n== C: posted messages, one by one ==", flush=True)
    run_case("WM_MOUSEMOVE",
             lambda: win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lp))
    run_case("WM_MOUSEMOVE + MK_LBUTTON",
             lambda: win.post_message(pi.hwnd, win.WM_MOUSEMOVE, win.MK_LBUTTON, lp))
    run_case("WM_LBUTTONDOWN", lambda: win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lp))
    win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
    time.sleep(0.2)
    run_case("WM_LBUTTONUP alone", lambda: win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp))
    run_case("WM_LBUTTONDOWN to top-level hwnd",
             lambda: win.post_message(game, win.WM_LBUTTONDOWN, win.MK_LBUTTON,
                                      win._make_lparam(*win._client_pt(game, sx, sy))))
    win.post_message(game, win.WM_LBUTTONUP, 0,
                     win._make_lparam(*win._client_pt(game, sx, sy)))
    time.sleep(0.2)

    print("\n== D: down + release capture 5ms later ==", flush=True)

    def down_then_release():
        win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lp)
        time.sleep(0.005)
        with_thread(tid, lambda: user32.ReleaseCapture())

    reset("D")
    down_then_release()
    hit, dt = watch(1.2)
    print("  %-42s fg_game=%-5s dt=%.3fs  now=%s" % ("WM_LBUTTONDOWN + ReleaseCapture", hit, dt, name(fg())), flush=True)
    win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
    time.sleep(0.2)

    print("\n== E: can we pull our window back after a down? ==", flush=True)
    reset("E")
    win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lp)
    hit, dt = watch(0.8)
    print("  down -> fg_game=%s dt=%.3f" % (hit, dt), flush=True)
    t0 = time.time()
    ok = pull_foreground(console())
    print("  pull back ok=%s after %.3fs fg=%s" % (ok, time.time() - t0, name(fg())), flush=True)
    win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lp)
    time.sleep(0.3)
    with_thread(tid, lambda: user32.ReleaseCapture())
    print("  after up: fg=%s" % name(fg()), flush=True)

    reset("end")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
