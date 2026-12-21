"""诊断：PostInput 按住鼠标时，游戏窗口有没有抢走系统鼠标。

跑法（管理员，控制台会自己弹 UAC）：

    python tools/mouseprobe.py

它只做三件事：
  1) 按住转盘 3 秒（等于抛一竿），期间每 0.1s 记录
     真实光标位置 / 光标是否被隐藏 / 前台窗口 / 光标是否被裁剪 / 各线程的鼠标捕获；
  2) 松开后再记录 1.5 秒，看捕获有没有残留；
  3) 如果捕获确实落在游戏线程上，试着用 AttachThreadInput + ReleaseCapture
     把它收回来，看能不能成功、游戏会不会受影响。

输出全英文（控制台是 GBK，中文容易报错），日志在 _t/mouseprobe.log。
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

CURSOR_SHOWING = 0x0001


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hwndActive", wt.HWND),
        ("hwndFocus", wt.HWND),
        ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND),
        ("hwndMoveSize", wt.HWND),
        ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hCursor", wt.HANDLE),
        ("ptScreenPos", wt.POINT),
    ]


def tid_of(hwnd: int) -> int:
    return int(user32.GetWindowThreadProcessId(wt.HWND(hwnd), None))


def thread_info(tid: int):
    g = GUITHREADINFO()
    g.cbSize = ctypes.sizeof(g)
    if not user32.GetGUIThreadInfo(tid, ctypes.byref(g)):
        return None
    return g


def win_name(hwnd: int) -> str:
    if not hwnd:
        return "-"
    n = user32.GetWindowTextLengthW(wt.HWND(hwnd))
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(wt.HWND(hwnd), buf, n + 1)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(wt.HWND(hwnd), cls, 256)
    title = buf.value.encode("ascii", "replace").decode("ascii")
    return "%s[%s]" % (title, cls.value)


def cursor() -> tuple[int, int, str]:
    ci = CURSORINFO()
    ci.cbSize = ctypes.sizeof(ci)
    if not user32.GetCursorInfo(ctypes.byref(ci)):
        return (-1, -1, "?")
    vis = "shown" if ci.flags & CURSOR_SHOWING else "HIDDEN"
    return (ci.ptScreenPos.x, ci.ptScreenPos.y, vis)


def clip() -> tuple[int, int, int, int]:
    r = wt.RECT()
    user32.GetClipCursor(ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def sample(tag: str, tids: dict[str, int]) -> dict[str, int]:
    fg = int(user32.GetForegroundWindow())
    x, y, vis = cursor()
    print("%-8s fg=0x%08X %-34s cursor=(%4d,%4d) %-6s clip=%s"
          % (tag, fg, win_name(fg), x, y, vis, clip()), flush=True)
    caps: dict[str, int] = {}
    for name, tid in tids.items():
        g = thread_info(tid)
        if g is None:
            print("         %-10s <GetGUIThreadInfo failed>" % name, flush=True)
            continue
        caps[name] = int(g.hwndCapture or 0)
        print("         %-10s tid=%d cap=0x%08X active=0x%08X focus=0x%08X flags=0x%X"
              % (name, tid, int(g.hwndCapture or 0), int(g.hwndActive or 0),
                 int(g.hwndFocus or 0), g.flags), flush=True)
    return caps


def try_release(name: str, tid: int) -> None:
    cur = int(kernel32.GetCurrentThreadId())
    attached = bool(user32.AttachThreadInput(cur, tid, True))
    try:
        ok = bool(user32.ReleaseCapture())
        print("   ReleaseCapture(%s, tid=%d) attached=%s ok=%s"
              % (name, tid, attached, ok), flush=True)
    finally:
        if attached:
            user32.AttachThreadInput(cur, tid, False)


def main() -> int:
    w = win.find_window("墨迹大侠")
    if not w:
        print("game window not found")
        return 2
    reason = win.input_blocked(w)
    if reason:
        print("input blocked (need admin):", reason)
        return 3

    pi = win.PostInput(w)
    print("top hwnd=0x%08X class=%s frame=%s" % (w.hwnd, w.class_name, w.frame))
    print("input target=0x%08X class=%s"
          % (pi.hwnd, win_name(pi.hwnd).split("[")[-1].rstrip("]")))

    tids = {
        "top": tid_of(w.hwnd),
        "target": tid_of(pi.hwnd),
        "fg": tid_of(int(user32.GetForegroundWindow())),
    }
    tids = {k: v for k, v in tids.items() if v}
    print("threads:", tids)

    # 先关掉弹窗，免得按住的地方不是转盘
    im = win.grab_window(w)
    if hook.dialog_open(im):
        print("dialog open -> dismiss")
        for _ in range(5):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(win.grab_window(w)):
                break

    print("\n--- baseline ---", flush=True)
    for i in range(4):
        sample("base%d" % i, tids)
        time.sleep(0.15)

    print("\n--- hold down via PostInput (%s) ---" % (hook.DIAL,), flush=True)
    pi.down(*hook.DIAL)
    caps: dict[str, int] = {}
    t0 = time.time()
    n = 0
    while time.time() - t0 < 3.0:
        caps = sample("hold%02d" % n, tids)
        n += 1
        time.sleep(0.1)

    pi.up(*hook.DIAL)
    print("\n--- after up ---", flush=True)
    for i in range(6):
        sample("up%d" % i, tids)
        time.sleep(0.15)

    # 收捕获试验（游戏自己的捕获在松开后应该已经没了；这里主要验证
    # 「按住时强行收回来」这个动作本身可不可用）
    print("\n--- test AttachThreadInput + ReleaseCapture while holding ---", flush=True)
    pi.down(*hook.DIAL)
    time.sleep(0.3)
    caps = sample("hold2", tids)
    for name, h in caps.items():
        if h:
            print("   capture owner from %s: 0x%08X %s" % (name, h, win_name(h)), flush=True)
            owner_tid = tid_of(h)
            try_release(name, owner_tid)
    time.sleep(0.3)
    sample("rel", tids)
    pi.up(*hook.DIAL)
    time.sleep(0.3)
    sample("done", tids)

    print("\n--- final state ---", flush=True)
    sample("final", tids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
