"""钓鱼大赛页面诊断（需要管理员权限运行）。

用途
----
「钓鱼大赛」的钓鱼页和普通渔场不太一样（标题、排行榜、结算窗都可能不同）。
这个脚本只做**观察**，不改游戏状态：

1. 抓当前画面，记录亮度 / 暗像素 / main_screen / arc 状态；
2. 按普通抛竿方式点一次转盘（按住 CAST_SECS 秒）；
3. 之后 30 秒内持续抓帧，把 arc 是否出现、进度、弹窗时刻全部写进日志；
4. 关键帧存到 `_t/contest_run/`，最后如果出现结算窗，额外抠出
   鱼名 / 长度 / 出售按钮三块，方便核对格式。

用法（管理员）：
    python tools/contest_probe.py
    python tools/contest_probe.py --no-cast      # 只看当前画面，不抛竿
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from mjd import arc, color, fish, hook, length, win  # noqa: E402

OUT = ROOT / "_t" / "contest_run"


def log(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-cast", action="store_true", help="只观察，不抛竿")
    ap.add_argument("--cast-secs", type=float, default=hook.CAST_MAX)
    ap.add_argument("--watch", type=float, default=30.0)
    ap.add_argument("--bot", action="store_true", help="跑完整的 HookBot 循环（真正测试能不能钓）")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--mode", default=hook.MODE_FEED, choices=[hook.MODE_FEED, hook.MODE_COINS])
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
    im.save(OUT / "00_before.png")
    st = arc.analyze(im)
    log("=== 抛竿前 ===")
    log(f"  size={im.size} bright={hook.brightness(im):.1f} dark={hook.dark_frac(im):.3f} "
        f"dialog={hook.dialog_open(im)}")
    log(f"  main_screen={hook.main_screen(im)} arc_present={st.present} "
        f"zone={st.zone_span} prog={st.prog_frac*100:.0f}%")

    if hook.dialog_open(im):
        log("当前有弹窗，先点暗区关掉")
        for _ in range(4):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(grab()):
                break
        im = grab()
        im.save(OUT / "01_after_dismiss.png")

    if a.no_cast:
        log("--no-cast：不抛竿，结束")
        return 0

    if a.bot:
        # 跑真正的机器人循环：这是「这个页面能不能钓」的直接答案
        log(f"=== HookBot 模式={a.mode} 轮数={a.rounds} ===")
        bot = hook.HookBot(act=True, mode=a.mode, min_len=65.0, log=log,
                           dialog_dir=OUT / "dialogs")
        # 诊断：等咬钩时如果冒出弹窗，存一帧看看是什么（鱼箱满/公告/活动）
        orig_wait = bot.wait_minigame
        diag_n = [0]

        def wait_dbg(*args, **kwargs):
            r = orig_wait(*args, **kwargs)
            if r is None and getattr(bot, "wait_dim", False):
                diag_n[0] += 1
                try:
                    bot.grab().save(OUT / f"80_waitdialog_{diag_n[0]}.png")
                    log(f"  [诊断] 等咬钩时出现弹窗 → 80_waitdialog_{diag_n[0]}.png")
                except Exception as e:      # 存帧失败不影响正事
                    log(f"  [诊断] 存帧失败: {e!r}")
            return r

        bot.wait_minigame = wait_dbg
        try:
            for i in range(1, a.rounds + 1):
                t = time.time()
                at = bot.run_once(i)
                log(f"ROUND {i} 用时 {time.time()-t:.1f}s 结果={at.result} "
                    f"长度={at.length} 动作={at.action}")
                log("  " + bot.track_stats())
                if at.result in ("stuck", "stopped"):
                    break
        finally:
            bot.release()
        log(f"帧/日志已写入 {OUT}")
        return 0

    # ---- 抛竿（与 HookBot.cast 完全一致）
    dial = hook.DIAL
    log(f"=== 抛竿：按住 {dial} {a.cast_secs:.2f}s ===")
    pi.down(*dial)
    time.sleep(a.cast_secs)
    pi.up(*dial)

    # ---- 观察
    t0 = time.time()
    n_saved = 0
    was_present = False
    dialog_seen = None
    logs = []
    while time.time() - t0 < a.watch:
        im = grab()
        el = time.time() - t0
        dark = hook.dark_frac(im)
        is_dlg = dark >= hook.DARK_FRAC
        st = arc.analyze(im)
        line = (f"t={el:5.2f}s bright={hook.brightness(im):5.1f} dark={dark:.2f} "
                f"main={int(hook.main_screen(im))} arc={int(st.present)} "
                f"zone={st.zone_span[0]:.0f}~{st.zone_span[1]:.0f} prog={st.prog_frac*100:3.0f}%")
        log(line)
        logs.append(line)

        # 存关键帧：小游戏刚出现 / 每 1.5s / 弹窗第一次出现
        save = False
        if st.present and not was_present:
            save = True
        elif st.present and n_saved < 8 and int(el * 2) % 3 == 0:
            save = True
        if is_dlg and dialog_seen is None:
            dialog_seen = im.copy()
            save = True
        if save:
            im.save(OUT / f"{n_saved+10:02d}_t{el:05.2f}.png")
            n_saved += 1
        was_present = st.present

        if is_dlg and el > 1.0:
            # 弹窗停留 2 帧就够判断了，再多也看不到新东西
            time.sleep(0.5)
            if hook.dialog_open(grab()):
                break
        time.sleep(0.18)

    # ---- 弹窗分析
    im = grab()
    log("=== 结束时 ===")
    log(f"  bright={hook.brightness(im):.1f} dark={hook.dark_frac(im):.3f} "
        f"dialog={hook.dialog_open(im)}")
    if dialog_seen is not None:
        dialog_seen.save(OUT / "90_dialog.png")
        val, text, dist = length.read_length_detail(dialog_seen)
        tier, cinfo = color.read_color(dialog_seen)
        btn = length.find_sell_btn(dialog_seen)
        kind = hook.classify_dialog(dialog_seen)
        log(f"  弹窗类型={kind} 长度={val} text={text!r} dist={dist:.2f}")
        log(f"  颜色={tier} {cinfo}")
        log(f"  出售按钮={btn}")
        # 抠出几块，方便看格式
        for name, box in {
            "name": (190, 240, 375, 330),
            "length": (160, 470, 400, 540),
            "buttons": (120, 540, 440, 660),
            "title": (150, 195, 410, 280),
        }.items():
            dialog_seen.crop(box).resize(((box[2] - box[0]) * 2, (box[3] - box[1]) * 2)).save(
                OUT / f"91_{name}.png")
        # 弹窗关掉，别把游戏丢在结算页
        for _ in range(4):
            pi.click(*hook.DIALOG_CLICK)
            time.sleep(0.6)
            if not hook.dialog_open(grab()):
                break
    (OUT / "log.txt").write_text("\n".join(logs), encoding="utf-8")
    log(f"帧/日志已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
