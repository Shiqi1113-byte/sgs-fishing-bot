"""
mumu.py — MuMu 模拟器 adb 通道封装（设备坐标系，与窗口大小/DPI 无关）

核心：
  截图 = adb exec-out screencap（raw RGBA，1600x900 约 180ms）
  点击 = adb shell input tap（约 65ms）
两者都在模拟器内部坐标系完成，Windows 窗口怎么缩放、挪到哪都不影响。
"""
import os
import re
import subprocess
import sys
import time

import numpy as np

# MuMu 12 常见 adb 路径（按顺序探测）
_ADB_CANDIDATES = [
    r"D:\Program Files\Netease\MuMu Player 12\nx_main\adb.exe",
    r"D:\Program Files\Netease\MuMu Player 12\nx_device\12.0\shell\adb.exe",
    r"C:\Program Files\Netease\MuMu Player 12\nx_main\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer\shell\adb.exe",
]
# MuMu 12 默认 adb 端口：16384(默认实例) / 16416(多开实例递推)
_ADB_PORTS = [16384, 16416, 16385, 7555]

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def tpl_root() -> str:
    """模板根目录：打包后取 _MEIPASS/tpl，源码运行取 项目根/tpl"""
    if getattr(sys, "_MEIPASS", None):
        return os.path.join(sys._MEIPASS, "tpl")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tpl")


class AdbError(RuntimeError):
    pass


def find_adb() -> str:
    env = os.environ.get("MUMU_ADB")
    if env and os.path.isfile(env):
        return env
    for p in _ADB_CANDIDATES:
        if os.path.isfile(p):
            return p
    # 兜底：从 MuMu 进程路径反推
    try:
        out = subprocess.run(
            ["wmic", "process", "where", "name='MuMuNxMain.exe'", "get", "ExecutablePath"],
            capture_output=True, text=True, timeout=10,
            creationflags=_CREATE_NO_WINDOW,
        ).stdout
        for line in out.splitlines():
            line = line.strip()
            if line.lower().endswith(".exe"):
                root = os.path.dirname(os.path.dirname(line))  # nx_main -> 安装根
                for sub in ("nx_main", r"nx_device\12.0\shell", r"nx_device\15.0\shell"):
                    cand = os.path.join(root, sub, "adb.exe")
                    if os.path.isfile(cand):
                        return cand
    except Exception:
        pass
    raise AdbError("找不到 adb.exe，请设置环境变量 MUMU_ADB 指向 MuMu 的 adb.exe")


class MuMu:
    def __init__(self, serial: str = None, adb_path: str = None):
        self.adb = adb_path or find_adb()
        self.serial = None
        self.serial = serial or self._connect()
        self.width, self.height = self.screen_size()

    # ---------- 底层 ----------
    def _run(self, args, binary=False, timeout=20, _retry=2):
        cmd = [self.adb] + (["-s", self.serial] if self.serial else []) + args
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=_CREATE_NO_WINDOW)
        if r.returncode != 0:
            err = r.stderr.decode("utf-8", "ignore")
            # adb server 被回收 / 连接掉线 → 自动重连一次再重试
            if _retry and any(k in err for k in ("not found", "offline", "closed", "device still")):
                try:
                    self.serial = None
                    self.serial = self._connect()
                    if self.serial:
                        return self._run(args, binary, timeout, _retry=False)
                except Exception:
                    pass
            # 高频注入偶发 INJECT_EVENTS 冲突 → 短暂退避后重试一次
            if _retry and "INJECT_EVENTS" in err:
                # 高频注入限流：退避后重试，最多 3 次
                time.sleep(0.35 * (3 - _retry))
                return self._run(args, binary, timeout, _retry=_retry - 1)
            raise AdbError(f"adb 失败 {args}: {err[:200]}")
        return r.stdout if binary else r.stdout.decode("utf-8", "ignore")

    def _connect(self) -> str:
        # 已在线的直接复用；优先选 MuMu 端口，避免多开时选到别的设备
        try:
            out = self._run(["devices"], timeout=8)
            devs = []
            for line in out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    devs.append(parts[0])
            for port in _ADB_PORTS:
                s = f"127.0.0.1:{port}"
                if s in devs:
                    return s
            if devs:
                return devs[0]
        except AdbError:
            pass
        for port in _ADB_PORTS:
            serial = f"127.0.0.1:{port}"
            try:
                subprocess.run([self.adb, "connect", serial], capture_output=True,
                               timeout=8, creationflags=_CREATE_NO_WINDOW)
                out = subprocess.run([self.adb, "-s", serial, "shell", "echo", "ok"],
                                     capture_output=True, timeout=8,
                                     creationflags=_CREATE_NO_WINDOW)
                if b"ok" in out.stdout:
                    return serial
            except Exception:
                continue
        raise AdbError("没能连上任何 MuMu 实例，确认模拟器已启动")

    # ---------- 查询 ----------
    def screen_size(self):
        """返回物理分辨率（原始方向，可能是竖屏 900x1600）。
        真实可用坐标以每帧 shape 为准，因为旋转会改变坐标系。"""
        m = re.search(r"(\d+)x(\d+)", self._run(["shell", "wm", "size"]))
        if not m:
            return 1600, 900
        return int(m.group(1)), int(m.group(2))

    def foreground(self) -> str:
        """当前前台包名。不同 Android 版本 dumpsys 字段不同，逐个兜底。"""
        try:
            out = self._run(["shell", "dumpsys", "window"])
        except AdbError:
            return ""
        for pat in (r"mCurrentFocus=Window\{\S+ \S+ ([^/\s]+)/",
                    r"mFocusedApp=.*?([A-Za-z][\w]*(?:\.[\w]+)+)/"):
            m = re.search(pat, out)
            if m:
                return m.group(1)
        return ""

    # ---------- 截图 ----------
    def shot(self) -> np.ndarray:
        """返回 BGR ndarray。raw RGBA 比 PNG 快约 3 倍。"""
        raw = self._run(["exec-out", "screencap"], binary=True, timeout=20)
        if len(raw) < 16:
            raise AdbError("截图返回为空")
        w = int.from_bytes(raw[0:4], "little")
        h = int.from_bytes(raw[4:8], "little")
        if w <= 0 or h <= 0 or w > 8192:
            raise AdbError(f"截图尺寸异常 {w}x{h}")
        need = 12 + 4 * w * h
        if len(raw) < need:
            raw = raw.ljust(need, b"\0")
        arr = np.frombuffer(raw, dtype=np.uint8, count=4 * w * h, offset=12)
        arr = arr.reshape(h, w, 4)
        # raw 是 RGBA，取前 3 通道并倒序才是 BGR（否则红蓝互换）
        return np.ascontiguousarray(arr[:, :, 2::-1])

    def shot_gray(self) -> np.ndarray:
        import cv2
        return cv2.cvtColor(self.shot(), cv2.COLOR_BGR2GRAY)

    # ---------- 输入 ----------
    def tap(self, x: int, y: int, jitter: int = 0):
        """设备坐标点击。jitter 随机抖动像素，模拟真人手抖。"""
        if jitter:
            rng = np.random.default_rng()
            x += int(rng.integers(-jitter, jitter + 1))
            y += int(rng.integers(-jitter, jitter + 1))
        self._run(["shell", "input", "tap", str(int(x)), str(int(y))])

    def swipe(self, x1, y1, x2, y2, ms=300):
        self._run(["shell", "input", "swipe", str(int(x1)), str(int(y1)),
                   str(int(x2)), str(int(y2)), str(int(ms))])

    def press(self, x, y, ms=500, keep_move=True):
        """真正的「按住」：motionevent DOWN -> (周期性 MOVE) -> UP。
        input swipe 原地按住只发 DOWN+UP，游戏常识别不到持续按压。"""
        x, y = int(x), int(y)
        # 短按走单条 input tap（1 次 adb 调用），比 motionevent 三连快一倍
        if ms <= 150:
            self._run(["shell", "input", "tap", str(x), str(y)], timeout=8)
            return
        self._run(["shell", "input", "motionevent", "DOWN", str(x), str(y)], timeout=10)
        t0 = time.perf_counter()
        try:
            while (time.perf_counter() - t0) * 1000 < ms:
                time.sleep(0.10)
                if keep_move and (time.perf_counter() - t0) * 1000 < ms - 80:
                    try:
                        self._run(["shell", "input", "motionevent", "MOVE", str(x), str(y)],
                                  timeout=6)
                    except AdbError:
                        break
        finally:
            self._run(["shell", "input", "motionevent", "UP", str(x), str(y)], timeout=10)

    def down(self, x, y):
        self._run(["shell", "input", "motionevent", "DOWN", str(int(x)), str(int(y))], timeout=10)

    def up(self, x, y):
        self._run(["shell", "input", "motionevent", "UP", str(int(x)), str(int(y))], timeout=10)

    def back(self):
        self._run(["shell", "input", "keyevent", "4"])

    def wake(self):
        """保持屏幕常亮并关闭锁屏，避免长时间挂机熄屏。"""
        for cmd in (["shell", "svc", "power", "stayon", "true"],
                    ["shell", "settings", "put", "system", "screen_off_timeout", "2147483647"]):
            try:
                self._run(cmd)
            except AdbError:
                pass

    def launch(self, package: str):
        self._run(["shell", "monkey", "-p", package,
                   "-c", "android.intent.category.LAUNCHER", "1"])


if __name__ == "__main__":
    m = MuMu()
    print("adb     :", m.adb)
    print("serial  :", m.serial)
    print("屏幕    :", m.width, "x", m.height)
    print("前台    :", m.foreground())
    t0 = time.perf_counter()
    for _ in range(5):
        img = m.shot()
    dt = (time.perf_counter() - t0) / 5 * 1000
    print(f"截图    : {img.shape} {dt:.0f} ms/帧 ({1000/dt:.1f} fps)")
