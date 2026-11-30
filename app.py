"""
app.py — 阿超钓鱼自动化 图形界面（全参数可调版）

所有调试参数分页暴露：时序 / 频率 / 补偿 / 点击坐标 / 滑动轨迹 / 力度条 / 阈值
改完点「保存参数」写 config.json，下次「开始」即生效。
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "tools"))


def cfg_path():
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(sys.executable), "config.json")
    return os.path.join(HERE, "config.json")


# (section, key, 中文标签, 单位, 类型)
FIELDS = [
    ("timing", [
        ("cast_to_lift_ms", "抛竿→提竿", "ms", int),
        ("lift_to_hold_ms", "提竿→长按", "ms", int),
        ("hold_ms", "开局长按收线", "ms", int),
        ("adjust_every_ms", "读图微调间隔", "ms", int),
        ("cast_verify_ms", "抛竿后校验等待", "ms", int),
        ("settle_timeout_s", "等结算超时", "s", float),
    ]),
    ("freq", [
        ("swing_period_ms", "摆杆间隔(独立)", "ms", int),
        ("reel_swipe_ms", "收线上滑间隔", "ms", int),
        ("click_per_sec", "点击频率(主力)", "次/秒", float),
        ("cps_fast", "偏低时点击频率", "次/秒", float),
        ("cps_slow", "偏高时点击频率", "次/秒", float),
        ("click_ms", "单次点击按住时长", "ms", int),
        ("swing_ms", "摆杆单次滑动时长", "ms", int),
        ("swing_dx", "摆杆左右幅度", "px", int),
    ]),
    ("comp", [
        ("enabled", "启用降压(1/0)", "", "bool"),
        ("high_fill", "降压触发条位", "px", int),
        ("pause_s", "降压停手时长", "s", float),
        ("pause_cooldown_s", "降压冷却", "s", float),
        ("gap_s", "补偿点击间隔", "s", float),
        ("px_per_click", "一次点击涨多少", "px", float),
        ("settle_s", "补偿后等生效", "s", float),
        ("aim_offset", "补偿目标=竖线+", "px", int),
        ("band_lo", "低于竖线多少算掉出", "px", int),
        ("band_hi", "高于竖线多少算过高", "px", int),
    ]),
    ("taps", [
        ("lift", "提竿按钮", "x,y", "point"),
        ("reel", "收线按钮", "x,y", "point"),
        ("again", "再钓一次", "x,y", "point"),
        ("cast_tap", "开始钓鱼(点击式)", "x,y", "point"),
        ("bait_icon", "鱼饵大图标", "x,y", "point"),
        ("swing_center", "摆杆盘中心", "x,y", "point"),
    ]),
    ("swipes", [
        ("cast", "抛竿上滑", "x1,y1,x2,y2,ms", "swipe"),
        ("reel_big", "爆发上滑", "x1,y1,x2,y2,ms", "swipe"),
    ]),
    ("bar", [
        ("thr_line", "阈值竖线 x", "px", int),
        ("x0", "力度条左端 x", "px", int),
        ("x1", "力度条右端 x", "px", int),
        ("y0", "力度条上边 y", "px", int),
        ("y1", "力度条下边 y", "px", int),
        ("mid0", "取色带上 y", "px", int),
        ("mid1", "取色带下 y", "px", int),
        ("safe_max", "安全上限 x", "px", int),
        ("grow", "按住上涨速度", "px/s", float),
    ]),
    ("thr", [
        ("tpl", "模板匹配阈值", "", float),
        ("arrow", "爆发箭头阈值", "", float),
        ("panel_cream", "鱼饵面板判定", "", float),
    ]),
]


def fmt(v, typ):
    if typ == "point":
        return f"{v[0]},{v[1]}"
    if typ == "swipe":
        return ",".join(str(x) for x in v)
    if typ == "bool":
        return "1" if v else "0"
    return str(v)


def parse(text, typ):
    s = text.strip().replace("，", ",").replace(" ", "")
    parts = [p for p in s.split(",") if p]
    if typ == "point":
        if len(parts) != 2:
            raise ValueError("需要 x,y")
        return [int(float(parts[0])), int(float(parts[1]))]
    if typ == "swipe":
        if len(parts) != 5:
            raise ValueError("需要 x1,y1,x2,y2,ms")
        return [int(float(p)) for p in parts]
    if not parts:
        raise ValueError("空")
    if typ == "bool":
        return parts[0].lower() not in ("0", "false", "no", "off")
    if typ is int:
        return int(float(parts[0]))
    return float(parts[0])


class App:
    def __init__(self, root):
        self.root = root
        root.title("阿超钓鱼 · 自动脚本（全参数可调）")
        root.geometry("1000x800")
        root.minsize(900, 660)

        self.q = queue.Queue()
        self.bot = None
        self.thread = None
        self.widgets = {}

        top = ttk.Frame(root, padding=10)
        top.pack(fill="x")
        self.lbl_state = tk.Label(top, text="未启动", font=("Microsoft YaHei", 15, "bold"),
                                  fg="#c0392b")
        self.lbl_state.pack(side="left")
        self.btn_start = ttk.Button(top, text="开始", width=10, command=self.start)
        self.btn_start.pack(side="right", padx=4)
        self.btn_stop = ttk.Button(top, text="停止", width=10, command=self.stop, state="disabled")
        self.btn_stop.pack(side="right", padx=4)
        ttk.Button(top, text="打开配置文件", width=13,
                   command=self.open_cfg).pack(side="right", padx=4)
        self.btn_lic = ttk.Button(top, text="授权", width=8, command=self.show_license)
        self.btn_lic.pack(side="right", padx=4)

        opt = ttk.Frame(root, padding=(10, 0))
        opt.pack(fill="x")
        ttk.Label(opt, text="目标轮次").pack(side="left")
        self.var_cycles = tk.IntVar(value=10)
        ttk.Spinbox(opt, from_=1, to=999, width=6,
                    textvariable=self.var_cycles).pack(side="left", padx=(4, 16))
        ttk.Label(opt, text="战前确认：停在钓鱼界面 · 画面 1600×900 · 游戏在前台").pack(side="left")

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=False, padx=10, pady=(8, 4))
        self.nb = nb

        cfg = self.load_cfg()
        # 首次运行没有配置文件 → 自动生成一份，方便用户直接改
        if not os.path.exists(cfg_path()):
            try:
                with open(cfg_path(), "w", encoding="utf-8") as _f:
                    json.dump(cfg, _f, indent=2, ensure_ascii=False)
            except Exception:
                pass
        titles = {"timing": "时序", "freq": "频率", "comp": "补偿",
                  "taps": "点击坐标", "swipes": "滑动轨迹", "bar": "力度条", "thr": "阈值"}
        for sec, items in FIELDS:
            page = ttk.Frame(nb, padding=10)
            nb.add(page, text=titles.get(sec, sec))
            for i, (key, label, unit, typ) in enumerate(items):
                cell = ttk.Frame(page)
                cell.grid(row=i, column=0, sticky="w", pady=3)
                ttk.Label(cell, text=label, width=18).pack(side="left")
                v = tk.StringVar(value=fmt(cfg.get(sec, {}).get(key, 0), typ))
                self.widgets[(sec, key)] = v
                ttk.Entry(cell, textvariable=v, width=22).pack(side="left")
                if unit:
                    ttk.Label(cell, text=unit, width=14, foreground="#888").pack(side="left")

        bf = ttk.Frame(root, padding=(10, 0))
        bf.pack(fill="x")
        ttk.Button(bf, text="保存参数", width=12, command=self.save_cfg).pack(side="left")
        ttk.Button(bf, text="恢复默认", width=12, command=self.reset_cfg).pack(side="left", padx=6)
        self.lbl_cfg = ttk.Label(bf, text="", foreground="#27ae60")
        self.lbl_cfg.pack(side="left", padx=10)

        box = ttk.Frame(root, padding=(10, 4))
        box.pack(fill="both", expand=True)
        self.txt = tk.Text(box, font=("Consolas", 10), wrap="none", bg="#1e1e1e", fg="#d4d4d4")
        sb = ttk.Scrollbar(box, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        self.txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.status = tk.StringVar(value="就绪")
        bar = ttk.Frame(root)
        bar.pack(fill="x")
        ttk.Label(bar, textvariable=self.status, anchor="w", padding=(10, 4)).pack(side="left")
        self.var_lic = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.var_lic, anchor="e", padding=(10, 4),
                  foreground="#2980b9").pack(side="right")
        self.refresh_license()

        root.after(120, self.drain)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- 授权 ----------
    def refresh_license(self):
        from license import status_text, remaining, ensure
        ensure()
        self.var_lic.set(status_text())
        r = remaining()
        if r == 0:
            self.btn_lic.config(text="已用尽·点此解锁")
        elif r == -1:
            self.btn_lic.config(text="已解锁")
        else:
            self.btn_lic.config(text=f"授权 {r}")

    def show_license(self):
        from tkinter import simpledialog, messagebox
        import license as lic
        code = simpledialog.askstring(
            "使用授权",
            f"{lic.status_text()}\n\n输入解锁码可解除 {lic.LIMIT} 次限制：",
            parent=self.root)
        if not code:
            return
        if lic.unlock(code):
            messagebox.showinfo("成功", "已解锁，使用次数不再受限。")
        else:
            messagebox.showerror("失败", "解锁码不正确。")
        self.refresh_license()

    # ---------- 配置 ----------
    def load_cfg(self):
        from bot import load_config
        return load_config(cfg_path())

    def collect_cfg(self):
        from bot import default_config, apply_config
        cfg = default_config()
        bad = []
        for sec, items in FIELDS:
            for key, label, _unit, typ in items:
                try:
                    cfg[sec][key] = parse(self.widgets[(sec, key)].get(), typ)
                except Exception:
                    bad.append(label)
        apply_config(cfg)
        return cfg, bad

    def save_cfg(self, silent=False):
        cfg, bad = self.collect_cfg()
        try:
            with open(cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.lbl_cfg.config(text="保存失败")
            self.log(f"✗ 保存失败: {e}")
            self.log(f"  目标路径: {cfg_path()}")
            return
        msg = f"已保存 {time.strftime('%H:%M:%S')}"
        if bad:
            msg += f"（{len(bad)} 项格式有误，已用默认）"
        self.lbl_cfg.config(text=msg)
        if not silent:
            self.log(msg)

    def reset_cfg(self):
        from bot import default_config
        cfg = default_config()
        for sec, items in FIELDS:
            for key, _label, _unit, typ in items:
                self.widgets[(sec, key)].set(fmt(cfg[sec][key], typ))
        self.save_cfg()

    def open_cfg(self):
        p = cfg_path()
        if not os.path.exists(p):
            self.save_cfg(silent=True)
        if not os.path.exists(p):
            self.log(f"✗ 配置文件不存在且创建失败: {p}")
            self.log("  请检查程序所在目录是否有写入权限")
            return
        # 不用 os.startfile：它依赖 .json 的文件关联，没关联就弹「找不到应用程序」
        try:
            subprocess.Popen(["notepad.exe", p])
        except Exception:
            try:
                os.startfile(p)
            except Exception as e:
                self.log(f"✗ 打开失败: {e}")
                self.log(f"  文件位置: {p}")

    # ---------- 日志 ----------
    def log(self, msg):
        self.q.put(f"{time.strftime('%H:%M:%S')} {msg}")

    def drain(self):
        try:
            while True:
                line = self.q.get_nowait()
                self.txt.insert("end", line + "\n")
                self.txt.see("end")
        except queue.Empty:
            pass
        if self.thread and not self.thread.is_alive():
            self.thread = None
            self.refresh_license()
            self.btn_start.config(state="normal")
            self.btn_stop.config(state="disabled")
            self.lbl_state.config(text="已停止", fg="#7f8c8d")
        elif self.thread:
            self.lbl_state.config(text="运行中…", fg="#27ae60")
        self.root.after(120, self.drain)

    # ---------- 控制 ----------
    def start(self):
        if self.thread:
            return
        from license import allowed, status_text
        if not allowed():
            self.log("✗ 使用次数已达上限，请点右上「授权」输入解锁码")
            self.refresh_license()
            return
        self.txt.delete("1.0", "end")
        cycles = max(1, int(self.var_cycles.get()))
        cfg, bad = self.collect_cfg()
        if bad:
            self.log(f"[!] 参数格式有误，已用默认值：{'、'.join(bad)}")
        self.save_cfg(silent=True)
        self.thread = threading.Thread(target=self.work, args=(cycles, cfg), daemon=True)
        self.thread.start()
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")

    def work(self, cycles, cfg):
        try:
            from bot import FishingBot
            bot = FishingBot(logger=self.log, config=cfg)
            self.bot = bot
            img = bot.m.shot()
            fw, fh = img.shape[1], img.shape[0]
            self.log(f"设备 {bot.m.serial}  画面 {fw}x{fh}")
            if (fw, fh) != (1600, 900):
                self.log("[!] 画面不是 1600x900，脚本会立即停止")
                return
            bot.run(max_cycles=cycles)
        except Exception as e:
            self.log(f"✗ 出错: {type(e).__name__}: {e}")
        finally:
            self.bot = None

    def stop(self):
        if self.bot:
            self.bot.stop()          # 内部会置 running=False 并停掉后台视觉线程
            self.log("■ 收到停止指令…")

    def on_close(self):
        # 关窗口时自动保存，避免用户改完忘记点「保存参数」
        try:
            self.save_cfg(silent=True)
        except Exception:
            pass
        self.stop()
        time.sleep(0.2)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.15)
    except Exception:
        pass
    App(root)
    root.mainloop()
