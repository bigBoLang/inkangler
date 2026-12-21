"""查两件事：

1) 怎样发鼠标消息才不把游戏窗口顶到前台（伪造 WM_ACTIVATE / WS_EX_NOACTIVATE）；
2) 游戏窗口被别的窗口挡住（不是前台）时，画面还在不在动（Chrome 遮挡节流）。

前置：管理员权限（游戏是管理员跑的）。会临时开一个 Tk 小窗当“用户窗口”，
测试结束自动关掉，不写注册表、不改游戏文件。

    python tools/focusprobe.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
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

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WM_ACTIVATE = 0x0006
WA_ACTIVE = 1

user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]

game = 0
frame_hwnd = 0
out: list[str] = []


def log(msg: str) -> None:
    out.append(msg)
    print(msg, flush=True)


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
    s = buf.value.encode("ascii", "replace").decode()
    return "%s[%s]" % (s or "?", cls.value)


def exstyle(hwnd: int) -> int:
    return int(user32.GetWindowLongPtrW(wt.HWND(hwnd), GWL_EXSTYLE)) & 0xFFFFFFFF


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("flags", wt.DWORD),
        ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND), ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


def gti(hwnd: int):
    tid = int(user32.GetWindowThreadProcessId(wt.HWND(hwnd), None))
    g = GUITHREADINFO()
    g.cbSize = ctypes.sizeof(g)
    if not user32.GetGUIThreadInfo(tid, ctypes.byref(g)):
        return None
    return g


def state() -> str:
    g = gti(game)
    cap = int(g.hwndCapture or 0) if g else -1
    return "fg=%s cap=%s" % (name(fg()), name(cap) if cap > 0 else ("none" if cap == 0 else "?"))


def watch(seconds: float = 0.7) -> tuple[bool, float]:
    t0 = time.time()
    while time.time() - t0 < seconds:
        if fg() == game:
            return True, time.time() - t0
        time.sleep(0.004)
    return False, -1.0


def diff_score(a: Image.Image, b: Image.Image) -> float:
    x = np.asarray(a.convert("L"), dtype=np.int16)
    y = np.asarray(b.convert("L"), dtype=np.int16)
    if x.shape != y.shape:
        return -1.0
    return float(np.mean(np.abs(x - y)))


def run_tests(pi, lparam) -> None:
    time.sleep(0.8)

    def reset() -> None:
        # Tk 窗口本来就在前台；被抢走了就用同线程 SetForegroundWindow 拿回来
        if fg() != frame_hwnd:
            user32.SetForegroundWindow(wt.HWND(frame_hwnd))
            time.sleep(0.12)

    def case(label: str, action, post_watch: bool = True) -> None:
        reset()
        before = fg()
        action()
        hit, dt = watch()
        log("  %-46s fg_game=%-5s dt=%6.3fs  before=%s  now=%s"
            % (label, hit, dt, name(before), state()))

    log("== A. plain messages (expect stolen) ==")
    case("WM_MOUSEMOVE", lambda: win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lparam))
    case("WM_LBUTTONDOWN", lambda: win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lparam))
    win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lparam)
    time.sleep(0.15)

    log("== B. fake WM_ACTIVATE(WA_ACTIVE) before each message ==")
    def fake_act() -> None:
        win.post_message(game, WM_ACTIVATE, WA_ACTIVE, 0)
        time.sleep(0.02)

    case("WM_ACTIVATE + move", lambda: (fake_act(), win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lparam)))
    case("WM_ACTIVATE + down", lambda: (fake_act(), win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lparam)))
    win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lparam)
    time.sleep(0.15)
    case("WM_ACTIVATE + click twice (0.2s apart)", lambda: (
        fake_act(), win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lparam),
        time.sleep(0.1), win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lparam),
        time.sleep(0.1), fake_act(),
        win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lparam),
        time.sleep(0.1), win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lparam)))
    time.sleep(0.15)

    log("== C. WS_EX_NOACTIVATE ==")
    old = exstyle(game)
    try:
        user32.SetWindowLongPtrW(wt.HWND(game), GWL_EXSTYLE, old | WS_EX_NOACTIVATE)
        log("  style 0x%08X -> 0x%08X" % (old, exstyle(game)))
        case("NOACTIVATE + move", lambda: win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lparam))
        case("NOACTIVATE + down", lambda: win.post_message(pi.hwnd, win.WM_LBUTTONDOWN, win.MK_LBUTTON, lparam))
        win.post_message(pi.hwnd, win.WM_LBUTTONUP, 0, lparam)
        time.sleep(0.15)
    finally:
        user32.SetWindowLongPtrW(wt.HWND(game), GWL_EXSTYLE, old)
        log("  style restored: 0x%08X" % exstyle(game))

    log("== D. fake WM_ACTIVATE while game is covered by the Tk window ==")
    reset()


def render_test(pi, lparam) -> None:
    w = win.find_window("墨迹大侠")
    log("== E. render while foreground (baseline) ==")
    a = win.grab_window(w)
    time.sleep(1.5)
    b = win.grab_window(w)
    log("  visible   diff=%.3f" % diff_score(a, b))

    log("== F. render while covered + inactive ==")
    # 把 Tk 窗口铺到游戏上面，并让它保持前台
    user32.SetWindowPos(wt.HWND(frame_hwnd), wt.HWND_TOPMOST, 600, 0, 700, 1050, 0x0040)
    user32.SetForegroundWindow(wt.HWND(frame_hwnd))
    time.sleep(0.4)
    win.post_message(pi.hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
    win.post_message(pi.hwnd, win.WM_MOUSEMOVE, 0, lparam)
    time.sleep(0.6)
    log("  covered state: %s" % state())
    c = win.grab_window(w)
    time.sleep(1.5)
    d = win.grab_window(w)
    log("  covered   diff=%.3f" % diff_score(c, d))
    d.save(ROOT / "_t" / "covered1.png")
    c.save(ROOT / "_t" / "covered0.png")


def main() -> int:
    global game, frame_hwnd
    w = win.find_window("墨迹大侠")
    if not w:
        log("game window not found")
        return 2
    reason = win.input_blocked(w)
    if reason:
        log("input blocked (need admin): " + reason)
        return 3
    pi = win.PostInput(w)
    game = int(w.hwnd)

    root = tk.Tk()
    root.title("focusprobe-user-window")
    root.geometry("380x260+40+120")
    tk.Label(root, text="user window (keep me focused)", font=("Segoe UI", 12)).pack(expand=True)
    root.update()
    frame_hwnd = int(root.winfo_id())
    while frame_hwnd and user32.GetParent(wt.HWND(frame_hwnd)):
        frame_hwnd = int(user32.GetParent(wt.HWND(frame_hwnd)))
    log("game=0x%08X %s" % (game, name(game)))
    log("user window=0x%08X %s" % (frame_hwnd, name(frame_hwnd)))

    im = win.grab_window(w)
    if hook.dialog_open(im):
        log("dismiss dialog")
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    sx, sy = win.image_to_screen(w, *hook.DIAL)
    cx, cy = win._client_pt(pi.hwnd, sx, sy)
    lparam = win._make_lparam(cx, cy)

    def worker() -> None:
        try:
            run_tests(pi, lparam)
            render_test(pi, lparam)
        except Exception as e:  # noqa: BLE001
            log("ERROR: %r" % (e,))
        finally:
            out.append("__DONE__")

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t0 = time.time()
    while time.time() - t0 < 120:
        root.update()
        if "__DONE__" in out:
            break
        time.sleep(0.01)
    root.destroy()
    log("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
