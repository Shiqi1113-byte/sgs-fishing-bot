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

BG = "#eef2f7"
CARD = "#ffffff"
INK = "#21324a"
MUTED = "#7b8ba1"
ACCENT = "#2f6feb"
ACCENT_DARK = "#1f57c3"
BORDER = "#d9e2ee"
HEADER = "#162f4d"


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
        ("click_ms", "单次点击按住时长", "ms", int),
        ("swing_ms", "摆杆单次滑动时长", "ms", int),
        ("swing_dx", "摆杆左右幅度", "px", int),
    ]),
    ("comp", [
        ("enabled", "启用补偿(1/0)", "", "bool"),
        ("high_px", "偏高阈值", "px", int),
        ("low_px", "偏低阈值", "px", int),
        ("pause_s", "降压停手时长", "s", float),
        ("pause_cooldown_s", "降压冷却", "s", float),
        ("boost_cps", "增压频率(0关)", "次/秒", float),
        ("boost_s", "增压时长", "s", float),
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
        ("reel", "收线上滑", "x1,y1,x2,y2,ms", "swipe"),
    ]),
    ("bar", [
        ("thr_line", "阈值竖线 x", "px", int),
        ("safe_max", "安全上限 x", "px", int),
    ]),
    ("thr", [
        ("tpl", "模板匹配阈值", "", float),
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


def build_style(root):
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    st.configure(".", font=("Microsoft YaHei UI", 10), background=BG, foreground=INK)
    st.configure("TFrame", background=BG)
    st.configure("Card.TFrame", background=CARD)
    st.configure("TLabel", background=BG, foreground=INK)
    st.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(12, 6),
                 borderwidth=0, background="#e3ebf6", foreground=INK)
    st.map("TButton",
           background=[("active", "#d4e0f1"), ("disabled", "#edf1f7")],
           foreground=[("disabled", "#a9b6c7")])
    st.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                 font=("Microsoft YaHei UI", 10, "bold"))
    st.map("Accent.TButton",
           background=[("active", ACCENT_DARK), ("disabled", "#b9cbe8")],
           foreground=[("disabled", "#f3f7fd")])
    st.configure("Stop.TButton", background="#fde9e9", foreground="#c0392b")
    st.map("Stop.TButton",
           background=[("active", "#fad6d6"), ("disabled", "#f3f5f8")],
           foreground=[("disabled", "#b9c2cf")])
    st.configure("TEntry", fieldbackground="#ffffff", foreground=INK,
                 bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                 padding=5, insertcolor=INK)
    st.map("TEntry",
           bordercolor=[("focus", ACCENT)],
           lightcolor=[("focus", ACCENT)],
           darkcolor=[("focus", ACCENT)])
    st.configure("TSpinbox", fieldbackground="#ffffff", foreground=INK,
                 bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                 arrowsize=13, padding=4)
    st.map("TSpinbox",
           bordercolor=[("focus", ACCENT)],
           lightcolor=[("focus", ACCENT)],
           darkcolor=[("focus", ACCENT)])
    st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
    st.configure("TNotebook.Tab", background="#dfe7f2", foreground="#53657d",
                 padding=(15, 7), borderwidth=0, font=("Microsoft YaHei UI", 10))
    st.map("TNotebook.Tab",
           background=[("selected", CARD), ("active", "#eaf0f8")],
           foreground=[("selected", ACCENT_DARK), ("active", INK)])
    st.configure("TScrollbar", troughcolor="#f4f7fb", background="#c8d4e3",
                 bordercolor="#f4f7fb", arrowcolor="#7b8ba1")


class App:
    def __init__(self, root):
        self.root = root
        root.title("阿超钓鱼助手 · 自动脚本")
        root.geometry("1000x560")
        root.minsize(920, 500)
        root.configure(bg=BG)
        build_style(root)

        self.q = queue.Queue()
        self.bot = None
        self.thread = None
        self.widgets = {}

        cfg = self.load_cfg()
        if not os.path.exists(cfg_path()):
            try:
                with open(cfg_path(), "w", encoding="utf-8") as _f:
                    json.dump(cfg, _f, indent=2, ensure_ascii=False)
            except Exception:
                pass

        # ---------- 顶部标题栏 ----------
        hdr = tk.Frame(root, bg=HEADER, height=72)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        title_box = tk.Frame(hdr, bg=HEADER)
        title_box.pack(side="left", padx=22, pady=12)
        tk.Label(title_box, text="阿超钓鱼助手", bg=HEADER, fg="#ffffff",
                 font=("Microsoft YaHei UI", 18, "bold")).pack(anchor="w")
        tk.Label(title_box, text="MuMu 自动化 · 全参数可调", bg=HEADER, fg="#9fc0dd",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.lbl_state = tk.Label(hdr, text="未启动", bg="#243f60", fg="#ffd166",
                                  font=("Microsoft YaHei UI", 10, "bold"),
                                  padx=14, pady=6)
        self.lbl_state.pack(side="right", padx=22)

        # ---------- 底部状态栏 ----------
        sbar = tk.Frame(root, bg="#e2eaf4", height=30)
        sbar.pack(side="bottom", fill="x")
        sbar.pack_propagate(False)
        self.status = tk.StringVar(value="就绪")
        tk.Label(sbar, textvariable=self.status, bg="#e2eaf4", fg="#5b6f87",
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=14)
        self.var_lic = tk.StringVar(value="")
        tk.Label(sbar, textvariable=self.var_lic, bg="#e2eaf4", fg="#2f6feb",
                 font=("Microsoft YaHei UI", 9)).pack(side="right", padx=14)

        # ---------- 主体 ----------
        body = ttk.Frame(root, padding=(14, 12, 14, 8))
        body.pack(fill="both", expand=True)

        # 工具栏卡片
        toolbar = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        toolbar.pack(fill="x", pady=(0, 10))
        tbin = tk.Frame(toolbar, bg=CARD)
        tbin.pack(fill="x", padx=14, pady=10)

        tk.Label(tbin, text="目标轮次", bg=CARD, fg=INK,
                 font=("Microsoft YaHei UI", 10)).pack(side="left")
        self.var_cycles = tk.StringVar(value=str(cfg.get("max_cycles", 10)))
        ttk.Spinbox(tbin, from_=1, to=999, width=6, textvariable=self.var_cycles).pack(
            side="left", padx=(8, 4))
        tk.Label(tbin, text="轮", bg=CARD, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 16))
        tk.Label(tbin, text="停在钓鱼界面 · 画面 1600×900 · 游戏在前台",
                 bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")

        self.btn_start = ttk.Button(tbin, text="开始", width=8, style="Accent.TButton",
                                    command=self.start)
        self.btn_start.pack(side="right", padx=(6, 0))
        self.btn_stop = ttk.Button(tbin, text="停止", width=8, style="Stop.TButton",
                                   command=self.stop, state="disabled")
        self.btn_stop.pack(side="right", padx=6)
        self.btn_lic = ttk.Button(tbin, text="授权", width=8, command=self.show_license)
        self.btn_lic.pack(side="right", padx=6)
        ttk.Button(tbin, text="打开配置", width=9,
                   command=self.open_cfg).pack(side="right", padx=6)

        # 参数分页 + 日志分页
        nb = ttk.Notebook(body)
        nb.pack(fill="both", expand=True)
        self.nb = nb
        titles = {"timing": "时序", "freq": "频率", "comp": "补偿",
                  "taps": "点击坐标", "swipes": "滑动轨迹", "bar": "力度条", "thr": "阈值"}
        for sec, items in FIELDS:
            page = tk.Frame(nb, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
            nb.add(page, text=titles.get(sec, sec))
            gf = tk.Frame(page, bg=CARD)
            gf.pack(fill="both", expand=True, padx=18, pady=14)
            gf.columnconfigure(0, weight=1)
            gf.columnconfigure(1, weight=1)
            for i, (key, label, unit, typ) in enumerate(items):
                r, c = divmod(i, 2)
                cell = tk.Frame(gf, bg=CARD)
                cell.grid(row=r, column=c, sticky="w", padx=(0, 12), pady=7)
                tk.Label(cell, text=label, bg=CARD, fg=INK, width=15, anchor="w",
                         font=("Microsoft YaHei UI", 10)).pack(side="left")
                v = tk.StringVar(value=fmt(cfg.get(sec, {}).get(key, 0), typ))
                self.widgets[(sec, key)] = v
                ttk.Entry(cell, textvariable=v, width=21,
                          font=("Consolas", 10)).pack(side="left")
                tk.Label(cell, text=unit, bg=CARD, fg="#94a3b8", width=8, anchor="w",
                         font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(8, 0))

        self.log_page = tk.Frame(nb, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        nb.add(self.log_page, text="运行日志")
        lhead = tk.Frame(self.log_page, bg=CARD)
        lhead.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(lhead, text="运行日志", bg=CARD, fg=INK,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        ttk.Button(lhead, text="清空", width=6, command=self.clear_log).pack(side="right")
        lbox = tk.Frame(self.log_page, bg="#f7f9fc", highlightbackground=BORDER,
                        highlightthickness=1)
        lbox.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.txt = tk.Text(lbox, font=("Consolas", 10), wrap="word", relief="flat",
                           bg="#f7f9fc", fg="#2d3b4e", padx=10, pady=8,
                           insertbackground=INK, selectbackground="#cfe0f8")
        sb = ttk.Scrollbar(lbox, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        self.txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.txt.tag_configure("time", foreground="#8a9bb0")
        self.txt.tag_configure("ok", foreground="#1b7f4b")
        self.txt.tag_configure("err", foreground="#c0392b")
        self.txt.tag_configure("warn", foreground="#b7791f")
        self.txt.tag_configure("qte", foreground="#6b46c1")
        self.txt.configure(state="disabled")

        # 底部保存栏
        foot = tk.Frame(body, bg=BG)
        foot.pack(fill="x", pady=(8, 0))
        ttk.Button(foot, text="保存参数", width=11, command=self.save_cfg).pack(side="left")
        ttk.Button(foot, text="恢复默认", width=11, command=self.reset_cfg).pack(
            side="left", padx=8)
        self.var_saved = tk.StringVar(value="")
        tk.Label(foot, textvariable=self.var_saved, bg=BG, fg="#1b7f4b",
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=8)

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
            self.btn_lic.config(text="已用尽·解锁")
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

    def get_cycles(self, fix=False):
        try:
            v = int(float(str(self.var_cycles.get()).strip()))
        except Exception:
            v = 10
        v = max(1, min(999, v))
        if fix:
            self.var_cycles.set(str(v))
        return v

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
        cfg["max_cycles"] = self.get_cycles()
        apply_config(cfg)
        return cfg, bad

    def save_cfg(self, silent=False):
        cfg, bad = self.collect_cfg()
        try:
            with open(cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.var_saved.set("保存失败")
            self.log(f"✗ 保存失败: {e}")
            self.log(f"  目标路径: {cfg_path()}")
            return
        msg = f"已保存 {time.strftime('%H:%M:%S')}"
        if bad:
            msg += f"（{len(bad)} 项格式有误，已用默认）"
        self.var_saved.set(msg)
        if not silent:
            self.log(msg)

    def reset_cfg(self):
        from bot import default_config
        cfg = default_config()
        for sec, items in FIELDS:
            for key, _label, _unit, typ in items:
                self.widgets[(sec, key)].set(fmt(cfg[sec][key], typ))
        self.var_cycles.set("10")
        self.save_cfg()

    def open_cfg(self):
        p = cfg_path()
        if not os.path.exists(p):
            self.save_cfg(silent=True)
        if not os.path.exists(p):
            self.log(f"✗ 配置文件不存在且创建失败: {p}")
            self.log("  请检查程序所在目录是否有写入权限")
            return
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

    def clear_log(self):
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.configure(state="disabled")

    def _line_tag(self, msg):
        if "✗" in msg or "出错" in msg or "失败" in msg:
            return "err"
        if "✦ 斩杀" in msg:
            return "qte"
        if "⚠" in msg or "置信不足" in msg or "[!]" in msg:
            return "warn"
        if "✓" in msg or "★ 钓到鱼" in msg or "已保存" in msg:
            return "ok"
        return ""

    def _append_line(self, line):
        ts, msg = (line[:8], line[9:]) if len(line) > 9 else ("", line)
        tag = self._line_tag(msg)
        if ts:
            self.txt.insert("end", ts + " ", ("time",))
        if tag:
            self.txt.insert("end", msg + "\n", (tag,))
        else:
            self.txt.insert("end", msg + "\n")
        self.txt.see("end")

    def drain(self):
        lines = []
        try:
            while True:
                lines.append(self.q.get_nowait())
        except queue.Empty:
            pass
        if lines:
            self.txt.configure(state="normal")
            for line in lines:
                self._append_line(line)
            self.txt.configure(state="disabled")
        if self.thread and not self.thread.is_alive():
            self.thread = None
            self.refresh_license()
            self.btn_start.config(state="normal")
            self.btn_stop.config(state="disabled")
            self.lbl_state.config(text="已停止", fg="#b8c7da")
        elif self.thread:
            self.lbl_state.config(text="运行中", fg="#7ef0b2")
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
        self.clear_log()
        cycles = self.get_cycles(fix=True)
        cfg, bad = self.collect_cfg()
        if bad:
            self.log(f"[!] 参数格式有误，已用默认值：{'、'.join(bad)}")
        self.save_cfg(silent=True)
        self.nb.select(self.log_page)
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
            self.bot.stop()
            self.log("■ 收到停止指令…")

    def on_close(self):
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