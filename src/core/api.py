# -*- coding: utf-8 -*-
"""B 站接口封装

所有对外请求集中在这里：
  - 统一 UA / Referer（缺 Referer 直接 403）
  - 线程内独立 Session（Session 不保证线程安全）
  - 失败重试 + 线路兜底
"""

import json
import os
import random
import threading
import time

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

BASE_HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

API = "https://api.bilibili.com"

_tls = threading.local()

# 登录态：全线程共享的一套 cookie
_cookie = {}
_cookie_ver = 0


def set_cookie(d):
    """登录/退出时更新全局 cookie。已有线程的 Session 会按版本号重建。"""
    global _cookie, _cookie_ver
    _cookie = dict(d or {})
    _cookie_ver += 1


def has_cookie():
    return bool(_cookie.get("SESSDATA"))


def clear_cookie():
    set_cookie({})


class ApiError(Exception):
    def __init__(self, code, msg, path=""):
        self.code = code
        self.msg = msg
        self.path = path
        super().__init__("bili api %s -> code=%s %s" % (path, code, msg))


def sess():
    s = getattr(_tls, "s", None)
    if s is None or getattr(_tls, "ver", -1) != _cookie_ver:
        s = requests.Session()
        s.trust_env = False  # 不吃系统代理/环境变量，代理只听工具的开关
        s.headers.update(BASE_HEADERS)
        for k, v in _cookie.items():
            s.cookies.set(k, v, domain=".bilibili.com")
        _tls.s = s
        _tls.ver = _cookie_ver
    # 每次取会话都刷一遍：开关一动，下一次请求就换路（连接池按代理地址分开，不会串）
    s.proxies = _proxies()
    return s


def _shell_root():
    """从工具目录往上找箱子根（有 data/shell.json 的那一级）。"""
    here = os.path.dirname(os.path.abspath(__file__))      # .../tools/<id>/core
    cur = os.path.dirname(here)                            # .../tools/<id>
    for _ in range(4):
        cur = os.path.dirname(cur)
        if not cur or cur == os.path.dirname(cur):
            break
        if os.path.isfile(os.path.join(cur, "data", "shell.json")):
            return cur
    return ""


_PX = {"t": 0.0, "v": None}


def _proxy():
    """当前可用代理。

    环境变量 SUSA_PROXY 是工具**启动时**由箱子注入的，用户在工具箱里
    改完代理不会传播到已经在跑的进程。所以这里优先读箱子自己的设置
    文件 data/shell.json，读不到再退回环境变量。
    """
    now = time.time()
    if now - _PX["t"] < 1.0:
        return _PX["v"]
    val = None
    root = _shell_root()
    if root:
        try:
            with open(os.path.join(root, "data", "shell.json"), "r", encoding="utf-8") as fh:
                cfg = (json.load(fh) or {}).get("settings") or {}
            typ = str(cfg.get("proxyType") or "none")
            addr = str(cfg.get("proxyAddr") or "").strip()
            if typ in ("http", "socks5") and addr:
                val = typ + "://" + addr
        except (OSError, ValueError):
            val = None
        if val is None:
            p = (os.environ.get("SUSA_PROXY") or "").strip()
            val = p or None
    else:
        p = (os.environ.get("SUSA_PROXY") or "").strip()
        val = p or None
    _PX["t"] = now
    _PX["v"] = val
    return val


def use_proxy(on):
    global _USE_PROXY
    _USE_PROXY = bool(on)


_USE_PROXY = False


def _proxies():
    """开关关着就显式直连。

    requests 默认 trust_env=True，会自己捡 HTTP_PROXY / HTTPS_PROXY，
    在 Windows 上还会去读「Internet 选项」里的系统代理。那样「工具里没开
    代理」就不等于直连了。这里显式给出空值覆盖掉，代理只认自己的开关。
    """
    if not _USE_PROXY:
        return {"http": None, "https": None}
    p = _proxy()
    return {"http": p, "https": p} if p else {"http": None, "https": None}


def get_json(path, params=None, timeout=15, retries=2):
    last = None
    for attempt in range(retries + 1):
        try:
            r = sess().get(API + path, params=params, timeout=timeout,
                           proxies=_proxies())
            data = r.json()
            code = data.get("code")
            if code == 0:
                return data
            # -412 风控：等一下再试
            if code == -412 and attempt < retries:
                time.sleep(1.5 + attempt)
                continue
            raise ApiError(code, data.get("message"), path)
        except ApiError:
            raise
        except Exception as exc:
            last = exc
            if attempt < retries:
                time.sleep(0.6 * (attempt + 1))
                continue
    raise ApiError(-1, "request failed: %s" % last, path)


# ── 业务接口 ─────────────────────────────────────────────

def view(bvid=None, aid=None, timeout=15):
    params = {"bvid": bvid} if bvid else {"aid": aid}
    return get_json("/x/web-interface/view", params, timeout=timeout)["data"]


def pgc_season(season_id=None, ep_id=None, timeout=15):
    params = {}
    if season_id:
        params["season_id"] = season_id
    if ep_id:
        params["ep_id"] = ep_id
    d = get_json("/pgc/view/web/season", params, timeout=timeout)
    # pgc 接口把数据放在 result 下（不是 data）
    return d.get("result") or d.get("data") or {}


def nav(timeout=10):
    return get_json("/x/web-interface/nav", timeout=timeout)["data"]


def playurl_ugc(bvid, cid, timeout=15):
    params = {"bvid": bvid, "cid": cid, "qn": 127, "fnval": 4048, "fnver": 0, "fourk": 1}
    return get_json("/x/player/playurl", params, timeout=timeout)


def playurl_pgc(ep_id, cid, timeout=15):
    params = {"ep_id": ep_id, "cid": cid, "qn": 127, "fnval": 4048, "fnver": 0, "fourk": 1}
    return get_json("/pgc/player/web/playurl", params, timeout=timeout)


def follow_redirect(url, timeout=10):
    """b23.tv 短链跟随跳转，拿最终地址。"""
    try:
        r = sess().get(url, timeout=timeout, allow_redirects=True,
                       proxies=_proxies())
        return r.url
    except Exception:
        return url
