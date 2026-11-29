# -*- coding: utf-8 -*-
"""链接识别 + 解析成统一模型

统一模型（前端只认这一套）：

{
  "kind": "ugc_single" | "ugc_pages" | "ugc_season" | "pgc_season",
  "seasonId": 1733 | null,
  "title": "...", "cover": "...", "up": "...",
  "total": 45,
  "vipCount": 15,              # 已知需要大会员的条数（-1 表示未知）
  "sections": [{"title":"第一章", "start":0, "count":2}, ...],
  "items": [
    {"idx":"1", "title":"喵", "bvid":"BV..", "aid":1, "cid":2,
     "epId":null, "duration":1432, "badge":"", "section":"第一章"}
  ]
}
"""

import re

from . import api

QUALITY_LABEL = {
    127: "8K", 126: "杜比视界", 125: "4K HDR", 120: "4K",
    116: "1080P60", 112: "1080P+", 80: "1080P",
    74: "720P60", 64: "720P", 32: "480P", 16: "360P", 6: "240P",
}

CODE_ALIAS = {"hev": "HEVC", "hvc": "HEVC", "avc": "AVC", "av01": "AV1", "vp09": "VP9"}


# ── 链接识别 ─────────────────────────────────────────────

_RE_BV = re.compile(r"(BV[0-9A-Za-z]{10})")
_RE_AV = re.compile(r"(?:^|[^\w])av(\d+)", re.I)
_RE_EP = re.compile(r"ep(\d+)", re.I)
_RE_SS = re.compile(r"ss(\d+)", re.I)


def resolve(text):
    """返回 (kind, ident)。kind: bv / av / ep / ss"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("链接为空")

    if "b23.tv" in raw or "bili2233.cn" in raw:
        raw = api.follow_redirect(raw if raw.startswith("http") else "https://" + raw)

    m = _RE_BV.search(raw)
    if m:
        return "bv", m.group(1)

    if "/bangumi/" in raw:
        m = _RE_EP.search(raw)
        if m:
            return "ep", m.group(1)
        m = _RE_SS.search(raw)
        if m:
            return "ss", m.group(1)

    m = _RE_AV.search(raw)
    if m:
        return "av", m.group(1)

    m = _RE_EP.search(raw)
    if m:
        return "ep", m.group(1)

    m = _RE_SS.search(raw)
    if m:
        return "ss", m.group(1)

    raise ValueError("看不懂这个链接：%s" % raw[:120])


# ── 解析 ─────────────────────────────────────────────────

def parse(text):
    kind, ident = resolve(text)
    if kind in ("bv", "av"):
        return _parse_ugc(bv=ident if kind == "bv" else None,
                          aid=ident if kind == "av" else None)
    return _parse_pgc(season_id=ident if kind == "ss" else None,
                      ep_id=ident if kind == "ep" else None)


def _sec(seconds):
    try:
        return int(seconds)
    except Exception:
        return 0


def _parse_ugc(bv=None, aid=None):
    d = api.view(bvid=bv, aid=aid)
    owner = ((d.get("owner") or {}).get("name")) or ""
    cover = d.get("pic") or ""
    title = d.get("title") or ""

    season = d.get("ugc_season") or None
    pages = d.get("pages") or []

    items = []
    sections = []

    if season and (season.get("sections") or []):
        # UGC 合集：一个 section 一次返回全部
        for sec in season.get("sections") or []:
            stitle = (sec.get("title") or "").strip()
            start = len(items)
            for ep in sec.get("episodes") or []:
                arc = ep.get("arc") or {}
                items.append({
                    "idx": str(len(items) + 1),
                    "title": (ep.get("title") or arc.get("title") or "").strip(),
                    "bvid": ep.get("bvid"),
                    "aid": ep.get("aid"),
                    "cid": ep.get("cid"),
                    "epId": None,
                    "duration": _sec(arc.get("duration")),
                    "badge": "",
                    "section": stitle,
                    "cover": arc.get("pic") or "",
                })
            if len(items) > start:
                sections.append({"title": stitle, "start": start, "count": len(items) - start})
        kind = "ugc_season"
        total_title = season.get("title") or title
        mq = ""

    elif len(pages) > 1:
        for i, p in enumerate(pages):
            items.append({
                "idx": str(len(items) + 1),
                "title": (p.get("part") or "").strip() or ("P%d" % (i + 1)),
                "bvid": d.get("bvid"),
                "aid": d.get("aid"),
                "cid": p.get("cid"),
                "epId": None,
                "duration": _sec(p.get("duration")),
                "badge": "",
                "section": "",
                "cover": cover,
            })
        kind = "ugc_pages"
        total_title = title
        mq = ""

    else:
        items.append({
            "idx": "1",
            "title": title,
            "bvid": d.get("bvid"),
            "aid": d.get("aid"),
            "cid": (pages[0].get("cid") if pages else d.get("cid")),
            "epId": None,
            "duration": _sec(d.get("duration")),
            "badge": "",
            "section": "",
            "cover": cover,
        })
        kind = "ugc_single"
        total_title = title
        mq = ""

    return {
        "kind": kind,
        "seasonId": (season or {}).get("id"),
        "title": total_title,
        "cover": cover,
        "up": owner,
        "total": len(items),
        "vipCount": 0,
        "sections": sections,
        "items": items,
    }


def _parse_pgc(season_id=None, ep_id=None):
    d = api.pgc_season(season_id=season_id, ep_id=ep_id)

    title = d.get("title") or (d.get("season_title") or "")
    cover = d.get("cover") or d.get("horizontal_cover_1610") or ""
    up = ""
    for key in ("up_info", "publish"):
        if isinstance(d.get(key), dict):
            up = d[key].get("uname") or d[key].get("name") or up
            if up:
                break
    if not up:
        up = d.get("subtitle") or ""

    # 正片：episodes[]，同集号会重复出现（先「预告」后正片），保留非预告
    items = []
    seen = {}
    for ep in (d.get("episodes") or []):
        if not isinstance(ep, dict):
            continue
        eid = ep.get("id") or ep.get("ep_id")
        if not eid:
            continue
        key = str(ep.get("title") or "").strip() or str(eid)
        badge = (ep.get("badge") or "").strip()
        if key in seen:
            i = seen[key]
            if items[i]["badge"] == "预告" and badge != "预告":
                items[i] = _pgc_item(ep, items[i]["idx"])
            continue
        seen[key] = len(items)
        items.append(_pgc_item(ep, str(len(items) + 1), key))

    # 花絮 / 预告分组：数字标题（如 8.5）算番外并入正片并按集号插队，其余单独挂尾
    extras = []
    for group in (d.get("section") or []):
        gtitle = (group.get("title") or "").strip()
        for ep in (group.get("episodes") or []):
            if not isinstance(ep, dict):
                continue
            eid = ep.get("id") or ep.get("ep_id")
            if not eid or eid in [it["epId"] for it in items]:
                continue
            it = _pgc_item(ep, "", str(ep.get("title") or eid))
            it["section"] = gtitle
            extras.append(it)

    numeric = [e for e in extras if _as_float(e["idx"]) is not None]
    for e in numeric:
        e["section"] = ""  # 数字集号的番外并入正片，不再挂花絮标签
    rest = [e for e in extras if _as_float(e["idx"]) is None]
    merged = items + numeric

    # 全数字标题时按集号排序，让 8.5 / 10.5 落在正确位置
    if merged and all(_as_float(x["idx"]) is not None for x in merged):
        merged.sort(key=lambda x: _as_float(x["idx"]))

    items = merged + rest

    vip = 0
    for it in items:
        need = it["badge"] in ("会员", "付费", "独家")
        it["vip"] = need
        if need:
            vip += 1

    return {
        "kind": "pgc_season",
        "seasonId": d.get("season_id"),
        "title": title,
        "cover": cover,
        "up": up,
        "total": len(items),
        "vipCount": vip,
        "sections": [],
        "items": items,
    }


def _as_float(s):
    try:
        v = float(str(s).strip())
        return v
    except (TypeError, ValueError):
        return None


def _pgc_item(ep, idx, key_hint=None):
    dur = ep.get("duration") or 0
    try:
        dur = int(dur) // 1000
    except Exception:
        dur = 0
    no = str(ep.get("title") or "").strip()
    sub = (ep.get("long_title") or ep.get("share_copy") or "").strip()
    label = (no + " " + sub).strip() if sub else no
    return {
        "idx": key_hint or no or idx,
        "title": label or ("第 %s 集" % idx),
        "bvid": ep.get("bvid"),
        "aid": ep.get("aid"),
        "cid": ep.get("cid"),
        "epId": ep.get("id") or ep.get("ep_id"),
        "duration": dur,
        "badge": (ep.get("badge") or "").strip(),
        "section": "",
        "cover": ep.get("cover") or "",
    }


# ── 画质探测 ─────────────────────────────────────────────

def _code_of(codecs):
    head = (codecs or "").split(".")[0].lower()
    head = re.sub(r"\d+$", "", head)          # avc1 -> avc / hev1 -> hev
    return CODE_ALIAS.get(head, head.upper() or "-")


def _pick_audio(dash):
    audios = dash.get("audio") or []
    if not audios and dash.get("dolby") and dash["dolby"].get("audio"):
        audios = dash["dolby"]["audio"]
    if not audios:
        return None
    return max(audios, key=lambda a: a.get("bandwidth") or 0)


def quality(item, kind):
    """返回该集的可用画质 + 推荐档；未解锁则标记 locked。"""
    try:
        if kind == "pgc_season":
            data = api.playurl_pgc(item["epId"], item["cid"])
        else:
            data = api.playurl_ugc(item["bvid"], item["cid"])
    except api.ApiError as exc:
        return {"ok": False, "error": exc.msg or str(exc)}

    d = data.get("data") or data.get("result") or {}
    dash = d.get("dash") or None
    duration = item.get("duration") or 0

    if not dash:
        # 没有 dash：要么是试看片段（durl），要么整集无权限
        durl = d.get("durl") or []
        seg = sum(int(x.get("length") or 0) for x in durl) / 1000.0
        locked = bool(durl) and duration and seg < duration * 0.9
        return {
            "ok": True,
            "locked": locked or not durl,
            "qualities": [],
            "best": None,
            "label": "—",
            "code": None,
            "fps": None,
            "size": 0,
            "note": "需大会员" if (locked or not durl) else "",
        }

    vids = dash.get("video") or []
    aud = _pick_audio(dash) or {}
    abw = aud.get("bandwidth") or 0

    groups = {}
    for v in vids:
        qid = v.get("id")
        prev = groups.get(qid)
        if prev is None or (v.get("bandwidth") or 0) > (prev.get("bandwidth") or 0):
            groups[qid] = v

    qlist = []
    for qid, v in groups.items():
        bw = (v.get("bandwidth") or 0)
        size = (bw + abw) / 8.0 * duration if duration else 0
        qlist.append({
            "id": qid,
            "label": QUALITY_LABEL.get(qid, "Q%d" % qid),
            "w": v.get("width"),
            "h": v.get("height"),
            "fps": v.get("frameRate") or v.get("fps"),
            "code": _code_of(v.get("codecs")),
            "bandwidth": bw,
            "size": int(size),
        })
    qlist.sort(key=lambda x: (x["id"], x["bandwidth"]))

    if not qlist:
        return {"ok": True, "locked": True, "qualities": [], "best": None,
                "label": "—", "code": None, "fps": None, "size": 0, "note": "需大会员"}

    best = qlist[-1]
    return {
        "ok": True,
        "locked": False,
        "qualities": qlist,
        "best": best["id"],
        "label": best["label"],
        "code": best["code"],
        "fps": best["fps"],
        "size": best["size"],
        "res": "%dx%d" % (best["w"] or 0, best["h"] or 0),
        "note": "",
    }
