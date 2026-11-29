# -*- coding: utf-8 -*-
"""bilidown — 本地 HTTP 服务

端口协议（箱子硬要求）：
  1. 监听 127.0.0.1:0
  2. 拿到端口后往 stdout 打印且只打印一行 PORT=<数字>
  3. 之后 stdout 永久静默，所有日志走 stderr

退出协议：箱子会依次关闭 stdin / terminate / kill。
  - stdin 被关 -> 我们主动收尾退出
  - SIGTERM / SIGBREAK -> 同上
任何时刻被杀都不能坏数据：写盘一律 临时文件 + os.replace。
"""

import json
import mimetypes
import os
import socket
import sys
import threading
import signal
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")

sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "vendor"))
from core import parse as bparse  # noqa: E402
from core import api as bapi      # noqa: E402
from core import auth as bauth
from core import settings as bset    # noqa: E402
from core import downloader       # noqa: E402

VERSION = "1.0.1"

# 单用户本地工具：解析结果放在全局，一次只服务一个任务
STATE = {"model": None, "lock": threading.Lock()}

# Windows 文件名禁用字符，新建/改名时先挡掉再交给系统
_BAD_CHARS = '\\/:*?"<>|'


def _bad_name(name):
    """检查文件夹名，返回错误文案，空串表示合法。"""
    if not name:
        return "名字不能为空"
    if any(c in _BAD_CHARS for c in name):
        return '名字里不能有 \\ / : * ? " < > |'
    if name in (".", ".."):
        return "这个名字不能用"
    if len(name) > 100:
        return "名字太长了"
    return ""


def _videos_dir():
    """Windows 的「视频」文件夹真实位置（用户可能把它挪到别的盘）。

    优先问 Shell：FOLDERID_Videos = {18989B1D-99B5-455B-841C-AB7C74E4DDFC}。
    拿不到就按老规矩猜 %USERPROFILE%\\Videos，再不行退到用户主目录。
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            guid = GUID(
                0x18989B1D, 0x99B5, 0x455B,
                (ctypes.c_ubyte * 8)(0x84, 0x1C, 0xAB, 0x7C, 0x74, 0xE4, 0xDD, 0xFC),
            )
            buf = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(guid), 0, None, ctypes.byref(buf)
            )
            if hr == 0 and buf.value:
                path = buf.value
                ctypes.windll.ole32.CoTaskMemFree(buf)
                if os.path.isdir(path):
                    return path
        except Exception:
            pass
    home = os.path.expanduser("~")
    guess = os.path.join(home, "Videos")
    return guess if os.path.isdir(guess) else home


def log(*args):
    """唯一允许的日志出口：一律 stderr。"""
    try:
        print("[bilidown]", *args, file=sys.stderr, flush=True)
    except Exception:
        pass


def _ctype_for(path):
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in (
        "application/javascript",
        "application/json",
        "image/svg+xml",
    ):
        ctype += "; charset=utf-8"
    return ctype


class Handler(BaseHTTPRequestHandler):
    server_version = "bilidown/" + VERSION
    protocol_version = "HTTP/1.1"

    # 不往 stdout 写访问日志
    def log_message(self, fmt, *args):
        log("http", self.address_string(), fmt % args)

    def do_HEAD(self):
        self.do_GET(head_only=True)

    # ── POST ───────────────────────────────────────────
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json(400, {"ok": False, "error": "bad json"})

        if path == "/api/parse":
            return self._api_parse(payload)

        if path == "/api/login/qr":
            return self._json(200, bauth.gen_qr())

        if path == "/api/login/poll":
            return self._json(200, bauth.poll_qr())

        if path == "/api/logout":
            return self._json(200, bauth.logout())

        if path == "/api/dl/start":
            return self._json(200, self._dl_start(payload))

        if path == "/api/dl/pause":
            return self._json(200, {"ok": True, "st": downloader.ENGINE.pause_all()})

        if path == "/api/dl/resume":
            return self._json(200, {"ok": True, "st": downloader.ENGINE.resume_all()})

        if path == "/api/dl/cancel":
            return self._json(200, {"ok": True, "st": downloader.ENGINE.cancel_all()})

        if path == "/api/open":
            return self._json(200, self._open_dir(payload))

        if path == "/api/settings":
            out = (payload.get("out") or "").strip()
            if out:
                bset.update(out=out)
            return self._json(200, {"ok": True, "settings": bset.load()})
        if path == "/api/pickdir":
            return self._json(200, self._pick_dir(payload))

        if path == "/api/mkdir":
            return self._json(200, self._mkdir(payload))

        if path == "/api/rename":
            return self._json(200, self._rename(payload))

        if path == "/api/rmdir":
            return self._json(200, self._rmdir(payload))

        if path == "/api/proxy":
            on = bool(payload.get("on"))
            have = bool(bapi._proxy())
            if on and not have:
                return self._json(200, {"ok": False, "error": "未检测到代理，工具箱里开启代理后再试"})
            bapi.use_proxy(on)
            return self._json(200, {"ok": True, "on": on, "have": have})

        return self._json(404, {"ok": False, "error": "no route"})

    @staticmethod
    def _open_dir(payload):
        p = (payload.get("path") or "").strip()
        if not p:
            return {"ok": False, "error": "保存路径为空"}
        try:
            os.makedirs(p, exist_ok=True)
            os.startfile(p)  # noqa: S606 — 本地工具，路径由用户自己填
            return {"ok": True}
        except OSError as exc:
            return {"ok": False, "error": "打不开：%s" % exc}

    @staticmethod
    def _pick_dir(payload):
        """列目录，供页内自绘的文件夹选择器使用。

        不弹系统对话框：箱子里的工具视图一失焦，宿主有可能把它当异常处理，
        而且模态框属于子进程，出问题就是整页崩给你看。改成纯 HTTP 列目录。
        """
        raw = (payload.get("path") or "").strip().strip('"')
        if not raw:
            raw = _videos_dir()
        try:
            cur = os.path.abspath(raw)
        except OSError:
            return {"ok": False, "error": "这个位置不存在"}
        if not os.path.isdir(cur):
            return {"ok": False, "error": "这个位置不存在"}

        dirs = []
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if e.name.startswith("$"):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            dirs.append({"name": e.name, "path": e.path})
                    except OSError:
                        continue
        except OSError as exc:
            return {"ok": False, "error": "打不开这个目录：%s" % exc}

        dirs.sort(key=lambda d: d["name"].lower())
        parent = os.path.dirname(cur)
        if parent == cur:
            parent = ""
        drives = []
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            root = ch + ":\\"
            if os.path.exists(root):
                drives.append({"name": root, "path": root})
        return {"ok": True, "path": cur, "name": os.path.basename(cur) or cur,
                "parent": parent, "dirs": dirs, "drives": drives}

    @staticmethod
    def _mkdir(payload):
        parent = (payload.get("parent") or "").strip()
        name = (payload.get("name") or "").strip()
        bad = _bad_name(name)
        if bad:
            return {"ok": False, "error": bad}
        if not parent or not os.path.isdir(parent):
            return {"ok": False, "error": "要先选中一个文件夹"}
        dest = os.path.join(parent, name)
        if os.path.exists(dest):
            return {"ok": False, "error": "这里已经有同名的了"}
        try:
            os.mkdir(dest)
        except OSError as exc:
            return {"ok": False, "error": "建不了：%s" % exc}
        return {"ok": True, "path": dest, "name": name, "parent": os.path.abspath(parent)}

    @staticmethod
    def _rename(payload):
        src = (payload.get("path") or "").strip()
        name = (payload.get("name") or "").strip()
        bad = _bad_name(name)
        if bad:
            return {"ok": False, "error": bad}
        if not src or not os.path.isdir(src):
            return {"ok": False, "error": "这个位置不存在"}
        _drive, _tail = os.path.splitdrive(os.path.abspath(src))
        if _drive and _tail.strip("\\/") == "":
            return {"ok": False, "error": "盘符不能改名"}
        holder = os.path.dirname(os.path.abspath(src).rstrip("\\/"))
        if not holder or os.path.abspath(holder) == os.path.abspath(src):
            return {"ok": False, "error": "盘符不能改名"}
        if os.path.basename(src) == name:
            return {"ok": True, "path": src, "name": name, "parent": holder}
        dest = os.path.join(holder, name)
        if os.path.exists(dest):
            return {"ok": False, "error": "这里已经有同名的了"}
        try:
            os.rename(src, dest)
        except OSError as exc:
            return {"ok": False, "error": "改不了：%s" % exc}
        return {"ok": True, "path": dest, "name": name, "parent": holder}

    @staticmethod
    def _rmdir(payload):
        """只删空文件夹。里面有东西就让人自己去清，不替用户做主。"""
        src = (payload.get("path") or "").strip()
        if not src:
            return {"ok": False, "error": "没有选中文件夹"}
        if not os.path.isdir(src):
            return {"ok": False, "error": "这个位置不存在"}
        full = os.path.abspath(src).rstrip("\\/")
        _drive, _tail = os.path.splitdrive(full)
        if _drive and _tail.strip("\\/") == "":
            return {"ok": False, "error": "盘符不能删"}
        try:
            if os.listdir(full):
                return {"ok": False, "error": "文件夹里还有东西，先清空再删"}
            os.rmdir(full)
        except OSError as exc:
            return {"ok": False, "error": "删不掉：%s" % exc}
        return {"ok": True, "path": os.path.dirname(full)}

    def _dl_start(self, payload):
        items = payload.get("items") or []
        if not items:
            return {"ok": False, "error": "没有选中任何视频"}
        out = (payload.get("out") or "").strip() or os.path.join(
            os.path.expanduser("~"), "Downloads", "bilidown")
        try:
            os.makedirs(out, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": "保存路径不可用：%s" % exc}
        with STATE["lock"]:
            model = STATE["model"]
        st = downloader.ENGINE.start(
            items,
            out_dir=out,
            box=payload.get("box") or "mp4",
            save_cover=payload.get("cover") or False,
            cover=payload.get("coverUrl") or "",
            season_title=payload.get("season") or "",
            multi=bool(model and (model.get("total") or 0) > 1),
        )
        log("download start", len(items), "items ->", out)
        return {"ok": True, "st": st}

    def _api_parse(self, payload):
        url = (payload.get("url") or "").strip()
        if not url:
            return self._json(400, {"ok": False, "error": "链接为空"})
        try:
            model = bparse.parse(url)
        except bapi.ApiError as exc:
            log("parse api error", exc)
            msg = self._friendly(exc)
            return self._json(200, {"ok": False, "error": msg})
        except ValueError as exc:
            return self._json(200, {"ok": False, "error": str(exc)})
        except Exception as exc:  # pragma: no cover
            log("parse error", exc)
            return self._json(200, {"ok": False, "error": "解析失败：%s" % exc})

        with STATE["lock"]:
            STATE["model"] = model
        log("parsed", model["kind"], model["total"], "items")
        return self._json(200, {"ok": True, "model": model})

    @staticmethod
    def _friendly(exc):
        if exc.code == -404:
            return "稿件不存在或已被删除"
        if exc.code == -403:
            return "没有访问权限"
        if exc.code == -412:
            if bapi._USE_PROXY:
                return "请求被风控拦截：当前代理的出口 IP 被拦了，关掉代理或换一个再试"
            return "请求被风控拦截，稍后再试，或开启代理换个出口"
        if exc.code == 62002:
            return "稿件不可见"
        return "接口返回 %s：%s" % (exc.code, exc.msg or "未知错误")

    def do_GET(self, head_only=False):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/settings":
            return self._json(200, {"ok": True, "settings": bset.load()})
        if path == "/api/health":
            return self._json(200, {
                "ok": True,
                "version": VERSION,
                "pid": os.getpid(),
                "proxyHave": bool(bapi._proxy()),
                "ffmpeg": bool(downloader.find_ffmpeg()),
            })

        if path == "/api/account":
            try:
                return self._json(200, {"ok": True, "user": bauth.account_info()})
            except Exception as exc:  # pragma: no cover
                log("account fail", exc)
                return self._json(200, {"ok": False, "user": {"logged_in": False}, "error": str(exc)})

        if path == "/api/quality":
            return self._api_quality(parsed.query)

        if path == "/api/dl/status":
            snap = downloader.ENGINE.snapshot()
            snap["ffmpeg"] = bool(downloader.FFMPEG)
            return self._json(200, {"ok": True, "st": snap})

        if path == "/api/img":
            return self._api_img(parsed.query)

        if path in ("", "/"):
            path = "/index.html"

        rel = unquote(path).lstrip("/").replace("/", os.sep)
        if ".." in rel.split(os.sep):
            return self._text(403, "forbidden")

        for root in (STATIC, BASE):
            fp = os.path.join(root, rel)
            if os.path.isfile(fp):
                return self._file(fp, head_only)

        return self._text(404, "not found")

    def _api_quality(self, query):
        qs = parse_qs(query)
        try:
            start = int((qs.get("from") or ["0"])[0])
            end = int((qs.get("to") or [str(start + 1)])[0])
        except ValueError:
            return self._json(400, {"ok": False, "error": "bad range"})

        with STATE["lock"]:
            model = STATE["model"]
        if not model:
            return self._json(200, {"ok": False, "error": "还没有解析过链接"})

        items = model["items"]
        start = max(0, start)
        end = min(len(items), end)
        kind = model["kind"]

        from concurrent.futures import ThreadPoolExecutor

        def work(i):
            it = items[i]
            try:
                r = bparse.quality(it, kind)
            except Exception as exc:  # pragma: no cover
                log("quality fail", i, exc)
                r = {"ok": False, "error": str(exc)}
            r["i"] = i
            return r

        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(work, range(start, end)))

        return self._json(200, {"ok": True, "rows": rows})

    def _api_img(self, query):
        """封面图代理。
        B 站封面直连会被防盗链挡住，这里带上 Referer / UA 中转，
        并只允许自家域名，避免变成开放代理。"""
        qs = parse_qs(query)
        url = (qs.get("u") or [""])[0]
        if not url.startswith(("http://", "https://")):
            return self._text(400, "bad url")

        host = urlparse(url).hostname or ""
        allowed = ("hdslb.com", "bilivideo.com", "bilibili.com", "biliimg.com")
        if not any(host == d or host.endswith("." + d) for d in allowed):
            return self._text(403, "host not allowed")

        try:
            r = bapi.sess().get(url, timeout=12, stream=True)
            if r.status_code != 200:
                return self._text(502, "upstream %d" % r.status_code)
            body = r.content
            ctype = r.headers.get("Content-Type") or "image/jpeg"
        except Exception as exc:
            log("img proxy fail", exc)
            return self._text(502, "fetch error")

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _raw(self, code, body, ctype, head_only):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # 开发期禁用缓存，改了前端刷新就生效
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _file(self, fp, head_only):
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError:
            return self._text(500, "read error", head_only)
        self._raw(200, body, _ctype_for(fp), head_only)

    def _json(self, code, obj, head_only=False):
        self._raw(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                  "application/json; charset=utf-8", head_only)

    def _text(self, code, s, head_only=False):
        self._raw(code, s.encode("utf-8"), "text/plain; charset=utf-8", head_only)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _watch_stdin(stop_event, started_at):
    """箱子关闭 stdin 就是要我们退出了。

    但有些启动方式（Start-Process、某些 bat 壳）一开始 stdin 就是 EOF，
    不能把「刚启动就 EOF」当成退出信号，否则工具会秒退。
    规则：启动后 2 秒内的 EOF 忽略，之后才认。
    """
    try:
        while True:
            data = sys.stdin.buffer.read(1)
            if not data:
                break
    except Exception:
        pass
    elapsed = time.time() - started_at
    if elapsed < 2.0:
        log("stdin already EOF at %.2fs, ignored" % elapsed)
        return
    log("stdin closed -> shutting down")
    stop_event.set()


def main():
    # 0) 装上磁盘里的登录凭证（没有或解不开都当未登录）
    try:
        creds = bauth.boot()
        log("auth boot: %s" % ("loaded" if creds else "none"))
    except Exception as exc:  # pragma: no cover
        log("auth boot failed", exc)

    # 1) 先绑定监听，拿到系统分配的端口
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    port = sock.getsockname()[1]

    # 2) 只打印这一行，然后 stdout 永久静默
    sys.stdout.write("PORT=%d\n" % port)
    sys.stdout.flush()
    sys.stdout = sys.stderr

    log("v%s listening on 127.0.0.1:%d" % (VERSION, port))

    httpd = Server(("127.0.0.1", port), Handler, bind_and_activate=False)
    httpd.socket.close()
    httpd.socket = sock
    httpd.server_address = ("127.0.0.1", port)

    stop_event = threading.Event()

    def _bye(signum, _frame):
        log("signal", signum, "-> shutting down")
        stop_event.set()

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _bye)
            except (OSError, ValueError):
                pass

    threading.Thread(target=_watch_stdin, args=(stop_event, time.time()), daemon=True).start()

    def _serve():
        try:
            httpd.serve_forever(poll_interval=0.3)
        except Exception as exc:  # pragma: no cover
            log("serve error", exc)

    t = threading.Thread(target=_serve, daemon=True)
    t.start()

    # 主线程守候退出信号
    while not stop_event.wait(0.5):
        pass

    try:
        httpd.shutdown()
        httpd.server_close()
    except Exception:
        pass
    log("bye")


if __name__ == "__main__":
    main()
