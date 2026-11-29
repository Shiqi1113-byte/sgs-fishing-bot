"""
license.py — 使用计数与授权

规则：
    每成功钓到一条鱼计数 +1，累计 520 次后程序停止工作。
    输入解锁码可解除限制。

计数文件 license.json 与 exe 同目录。
"""
import hashlib
import json
import os
import sys

LIMIT = 520
# 只存哈希，源码里看不到明文解锁码
_UNLOCK_HASH = "f36981a9649dccceb97b404dd1615397ecc911f841d405a3c4d2c30c2ad99399"


def _path():
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "license.json")


def load():
    try:
        with open(_path(), encoding="utf-8") as f:
            d = json.load(f)
        return {"n": max(0, int(d.get("n", 0))), "u": bool(d.get("u", False))}
    except Exception:
        return {"n": 0, "u": False}


def save(d):
    try:
        with open(_path(), "w", encoding="utf-8") as f:
            json.dump({"n": int(d["n"]), "u": bool(d["u"])}, f)
    except Exception:
        pass


def ensure():
    """首次运行时落地一个计数文件，方便用户看到自己的使用情况。"""
    if not os.path.exists(_path()):
        save({"n": 0, "u": False})


def used():
    return load()["n"]


def is_unlocked():
    return load()["u"]


def remaining():
    d = load()
    if d["u"]:
        return -1                      # -1 表示无限制
    return max(0, LIMIT - d["n"])


def allowed():
    d = load()
    return d["u"] or d["n"] < LIMIT


def add(n=1):
    d = load()
    if d["u"]:
        return d["n"]
    d["n"] += n
    save(d)
    return d["n"]


def unlock(code):
    if hashlib.sha256(str(code).strip().encode()).hexdigest() == _UNLOCK_HASH:
        d = load()
        d["u"] = True
        save(d)
        return True
    return False


def status_text():
    d = load()
    if d["u"]:
        return f"已解锁 · 累计使用 {d['n']} 次"
    return f"剩余 {max(0, LIMIT - d['n'])} / {LIMIT} 次"
