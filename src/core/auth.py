# -*- coding: utf-8 -*-
"""登录与凭证存储

扫码流程（S1 实测定稿，别改）：
  1. GET /x/passport-login/web/qrcode/generate  -> url + qrcode_key
  2. 本地渲染二维码
  3. 每 2 秒 GET /x/passport-login/web/qrcode/poll?qrcode_key=xxx
     data.code: 86101 未扫码 / 86090 已扫码待确认 / 0 成功 / 86038 已过期
  4. 成功时 data.url 是 crossDomain 跳转链接，必须用【同一个 Session】GET 它，
     Set-Cookie 才会落进 jar。直接解析 query 拿不到 SESSDATA。

凭证用 Windows DPAPI 加密后落 %LOCALAPPDATA%\\bilidown\\auth.enc，
密钥由当前 Windows 账户派生，文件拷到别的机器/别的用户解不开。
"""

import base64
import ctypes
import io
import json
import os
import re
import sys
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(BASE, "vendor")
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

import qrcode                       # noqa: E402
from qrcode.image.svg import SvgPathImage   # noqa: E402

from . import api as bapi           # noqa: E402

PASSPORT = "https://passport.bilibili.com"
QR_TTL = 180                        # 秒
SCAN_GRACE = 60                     # 扫过码之后再过多久才判死（秒）

COOKIE_KEYS = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid")


# ── DPAPI ────────────────────────────────────────────────

class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _call(fn_name, data):
    fn = getattr(ctypes.windll.crypt32, fn_name)
    src, _keep = _blob(data)
    out = _BLOB()
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("%s failed (err=%s)" % (fn_name, ctypes.GetLastError()))
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(raw: bytes) -> bytes:
    return _call("CryptProtectData", raw)


def unprotect(blob: bytes) -> bytes:
    return _call("CryptUnprotectData", blob)


# ── 凭证文件 ─────────────────────────────────────────────

def data_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "bilidown")
    os.makedirs(d, exist_ok=True)
    return d


CRED_FILE = os.path.join(data_dir(), "auth.enc")


def load_creds():
    """读凭证；任何异常（换机器、文件损坏）都当成未登录，绝不崩。"""
    try:
        with open(CRED_FILE, "rb") as f:
            blob = f.read()
        if not blob:
            return {}
        raw = unprotect(base64.b64decode(blob))
        d = json.loads(raw.decode("utf-8"))
        return {k: v for k, v in d.items() if k in COOKIE_KEYS and v}
    except Exception as exc:
        return {}


def save_creds(creds):
    payload = {k: creds[k] for k in COOKIE_KEYS if creds.get(k)}
    if not payload:
        return False
    blob = base64.b64encode(protect(json.dumps(payload).encode("utf-8")))
    tmp = CRED_FILE + ".tmp"
    with open(tmp, "wb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CRED_FILE)
    return True


def clear_creds():
    try:
        os.remove(CRED_FILE)
    except OSError:
        pass


# ── 账号信息 ─────────────────────────────────────────────

def account_info():
    """调 nav 拿账号；未登录或失效返回 {logged_in: False}。"""
    if not bapi.has_cookie():
        return {"logged_in": False}
    try:
        d = bapi.nav()
    except bapi.ApiError as exc:
        if exc.code == -101:          # 未登录
            clear_creds()
            bapi.set_cookie({})
        return {"logged_in": False, "error": str(exc.msg or exc.code)}
    if not d.get("isLogin"):
        return {"logged_in": False}

    vip = d.get("vip") or {}
    lv = (d.get("level_info") or {}).get("current_level", 0)
    status = int(vip.get("status") or 0)
    vtype = int(vip.get("type") or 0)
    if status != 1:
        vip_label = "大会员"
        vip_on = False
    elif vtype == 2:
        vip_label = "年度大会员"
        vip_on = True
    else:
        vip_label = "大会员"
        vip_on = True

    return {
        "logged_in": True,
        "mid": d.get("mid"),
        "uname": d.get("uname") or "",
        "face": d.get("face") or "",
        "level": int(lv or 0),
        "vip_on": vip_on,
        "vip_label": vip_label,
        "vip_due": vip.get("due_date") or 0,
    }


# ── 扫码登录状态机 ───────────────────────────────────────

class _Login(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.sess = None
        self.key = ""
        self.deadline = 0.0
        self.scanned = False       # 手机端已经扫过码（86101 → 86090 之后置 True）
        self._deadcoded = False    # 已经就 86038 提示过一次「正在验证」
        self.state = "idle"        # idle | wait | scanned | verifying | ok | expired | error
        self.msg = ""
        self.user = None


LOGIN = _Login()


def _svg_of(text):
    img = qrcode.make(text, image_factory=SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    s = buf.getvalue().decode("utf-8")
    i = s.find("<svg")
    s = s[i:] if i >= 0 else s
    # 尺寸交给 CSS 控制
    s = re.sub(r'width="[^"]*"', 'width="100%"', s, count=1)
    s = re.sub(r'height="[^"]*"', 'height="100%"', s, count=1)
    return s


def gen_qr():
    """生成一张新码。串行化，避免并发把上一张的 key 冲掉。"""
    import requests
    with LOGIN.lock:
        s = requests.Session()
        s.headers.update(bapi.BASE_HEADERS)
        try:
            r = s.get(PASSPORT + "/x/passport-login/web/qrcode/generate", timeout=12)
            d = r.json()
        except Exception as exc:
            LOGIN.state = "error"
            LOGIN.msg = "获取二维码失败：%s" % exc
            return {"ok": False, "error": LOGIN.msg}
        if d.get("code") != 0:
            LOGIN.state = "error"
            LOGIN.msg = "接口返回 %s" % d.get("code")
            return {"ok": False, "error": LOGIN.msg}
        data = d.get("data") or {}
        LOGIN.sess = s
        LOGIN.key = data.get("qrcode_key") or ""
        LOGIN.scanned = False
        LOGIN._deadcoded = False
        LOGIN.deadline = time.time() + QR_TTL
        LOGIN.state = "wait"
        LOGIN.msg = ""
        LOGIN.user = None
        try:
            svg = _svg_of(data.get("url") or "")
        except Exception as exc:
            LOGIN.state = "error"
            return {"ok": False, "error": "二维码渲染失败：%s" % exc}
        return {"ok": True, "svg": svg, "ttl": QR_TTL}


def poll_qr():
    """前端每 2 秒调一次。"""
    with LOGIN.lock:
        if LOGIN.state == "ok":
            return {"state": "ok", "user": LOGIN.user}
        if LOGIN.state in ("idle", "error"):
            return {"state": LOGIN.state, "msg": LOGIN.msg}
        if not LOGIN.key or not LOGIN.sess:
            return {"state": "expired", "msg": "二维码已失效，请换一张"}

        # 过期判断：**已经扫过码的，不要一到点就判死**。
        # 用户常常是踩着最后几秒确认的，这边先报「已过期」再弹新码，
        # 手机上明明提示登录成功，电脑上却说失效，纯属误导。
        # 扫过码就再等一阵，让 B 站自己说结果；只有确实超时很久才收摊。
        overdue = time.time() - LOGIN.deadline
        if overdue > 0:
            if not LOGIN.scanned:
                LOGIN.state = "expired"
                LOGIN.msg = "二维码过期，即将刷新"
                return {"state": "expired", "msg": LOGIN.msg}
            if overdue > SCAN_GRACE:
                LOGIN.state = "expired"
                LOGIN.msg = "登录失败，即将刷新"
                return {"state": "expired", "msg": LOGIN.msg}

        sess = LOGIN.sess
        key = LOGIN.key

    # 网络请求不要占着锁
    try:
        r = sess.get(PASSPORT + "/x/passport-login/web/qrcode/poll",
                     params={"qrcode_key": key}, timeout=12)
        d = r.json()
    except Exception as exc:
        return {"state": "wait", "msg": "轮询失败，重试中：%s" % exc}

    data = d.get("data") or {}
    code = data.get("code")

    if code == 86101:
        # 扫过码又退回「未扫码」，多半是 B 站把码作废了
        with LOGIN.lock:
            was = LOGIN.scanned
        if was:
            return {"state": "verifying", "msg": "登录中…"}
        return {"state": "wait", "msg": "请用 B 站 App 扫码"}
    if code == 86090:
        with LOGIN.lock:
            LOGIN.scanned = True
        return {"state": "scanned", "msg": "扫码成功，请在移动端确认"}

    if code == 86038:
        with LOGIN.lock:
            was = LOGIN.scanned
            if was and not getattr(LOGIN, "_deadcoded", False):
                # 用户确实扫过码，B 站却说失效：先别急着报死，
                # 再观察几轮，多半是确认动作和轮询撞在了一起。
                LOGIN._deadcoded = True
                return {"state": "verifying", "msg": "登录中…"}
            LOGIN.state = "expired"
            LOGIN.msg = "二维码过期，即将刷新"
        return {"state": "expired", "msg": "二维码过期，即将刷新"}

    if code != 0:
        with LOGIN.lock:
            LOGIN.state = "error"
            LOGIN.msg = "登录失败：%s" % (data.get("message") or code)
        return {"state": "error", "msg": LOGIN.msg}

    # 扫码成功：拿 crossDomain，cookie 才会落进这个 session
    url = data.get("url") or ""
    if not url:
        with LOGIN.lock:
            LOGIN.state = "error"
            LOGIN.msg = "登录返回缺少跳转地址"
        return {"state": "error", "msg": LOGIN.msg}
    try:
        sess.get(url, timeout=12, allow_redirects=True)
    except Exception:
        pass

    jar = {c.name: c.value for c in sess.cookies if c.name in COOKIE_KEYS}
    if not jar.get("SESSDATA"):
        with LOGIN.lock:
            LOGIN.state = "error"
            LOGIN.msg = "没有拿到登录凭证，请重新扫码"
        return {"state": "error", "msg": LOGIN.msg}

    save_creds(jar)
    bapi.set_cookie(jar)
    user = account_info()

    with LOGIN.lock:
        LOGIN.state = "ok"
        LOGIN.user = user
        LOGIN.msg = ""
    return {"state": "ok", "user": user}


def logout():
    clear_creds()
    bapi.set_cookie({})
    with LOGIN.lock:
        LOGIN.state = "idle"
        LOGIN.key = ""
        LOGIN.sess = None
    return {"ok": True}


def boot():
    """启动时把磁盘上的凭证装进全局会话。"""
    creds = load_creds()
    if creds:
        bapi.set_cookie(creds)
    return creds
