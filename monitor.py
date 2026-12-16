"""
生成AIの「波」見張り番（最小試作）

やること（毎朝1回動かす想定）
  1. 公式ステータス（Claude / OpenAI / Google）のRSSを読み、障害が「進行中か・解決済みか」を判定
  2. Hacker Newsの無料検索APIで「nerfed / degraded / worse」などの声の量を数え、
     直近24時間がふだん（直近7日の1日平均）の何倍かを出す
     X（旧Twitter）も、キー（X_BEARER_TOKEN）を登録したときだけ、1日1回数える（日本語の声も入る）
     GitHubの不具合報告（各製品の公開リポジトリのIssue）も、題名に「劣化した」系の言葉がある件数を同じように比べる
  3. 前回からの「変化」だけを通知（GitHubのお知らせ＝メール。ほかに ntfy / Discord / LINE も設定すれば使える）
  4. docs/index.html（ダッシュボード）と docs/data.json を書き出す
  5. 一番上に「AI地図」（今のモデル・担当表・入れ替え案・Exbrainの片付け）を出す（aimap.py）

使うのはPython標準ライブラリだけ（pip install 不要）。
使い方:  python monitor.py            … 本番（ネットに取りに行く）
        python monitor.py --dry-run  … 通知を送らず、内容を画面に出すだけ
"""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aimap  # noqa: E402

BASE = Path(__file__).resolve().parent
JST = timezone(timedelta(hours=9))
UA = "ai-wave-watch/0.1 (personal monitor)"
HN_API = "https://hn.algolia.com/api/v1/search_by_date"
GH_SEARCH_API = "https://api.github.com/search/issues"  # 無料。鍵なしでも動く（GitHub Actionsでは自動の鍵で回数に余裕）
X_COUNTS_API = "https://api.x.com/2/tweets/counts/recent"  # 直近7日の投稿数（有料：1回 約0.005ドル）

# 障害の状態を表す言葉。説明文の中で「先に出てきた方」を今の状態とみなす
RESOLVED_WORDS = ["resolved", "completed", "postmortem", "解決"]
ONGOING_WORDS = ["investigating", "identified", "monitoring", "update",
                 "degraded", "partial outage", "major outage", "ongoing"]


# ---------- 取得まわり ----------
def fetch(url, timeout=20, headers=None):
    """URLの中身を文字列で返す。失敗したら None（1つ失敗しても全体は止めない）"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        print(f"[取得失敗] {url}: {e}", file=sys.stderr)
        return None


def strip_html(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_date(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)            # RSS形式
    except Exception:  # noqa: BLE001
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))  # Atom形式
        except Exception:  # noqa: BLE001
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_feed(text):
    """RSS / Atom のどちらでも、{id,title,link,date,body} のリストにする"""
    items = []
    root = ET.fromstring(text)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for it in root.iter("item"):  # RSS
        items.append({
            "id": (it.findtext("guid") or it.findtext("link") or "").strip(),
            "title": (it.findtext("title") or "").strip(),
            "link": (it.findtext("link") or "").strip(),
            "date": parse_date(it.findtext("pubDate")),
            "body": strip_html(it.findtext("description")),
        })
    for e in root.findall("a:entry", ns):  # Atom
        link = e.find("a:link", ns)
        items.append({
            "id": (e.findtext("a:id", default="", namespaces=ns)).strip(),
            "title": (e.findtext("a:title", default="", namespaces=ns)).strip(),
            "link": link.get("href", "") if link is not None else "",
            "date": parse_date(e.findtext("a:updated", default="", namespaces=ns)),
            "body": strip_html(e.findtext("a:content", default="", namespaces=ns)
                               or e.findtext("a:summary", default="", namespaces=ns)),
        })
    return items


def incident_state(item):
    """'resolved' か 'ongoing' を返す。
    本文（最新の更新が先頭）で先に出てくる状態語で判断。本文に無ければタイトルで判断"""
    title = item["title"].lower()
    if re.match(r"^\s*(resolved|completed)\b", title):  # Googleは題名の頭に状態が付く
        return "resolved"
    for text in (item["body"].lower(), title):
        hits_r = [text.find(w) for w in RESOLVED_WORDS if w in text]
        hits_o = [text.find(w) for w in ONGOING_WORDS if w in text]
        if hits_r or hits_o:
            return "resolved" if min(hits_r or [10**9]) < min(hits_o or [10**9]) else "ongoing"
    return "ongoing"  # 状態が書かれていなければ慎重に「進行中」扱い


def check_official(p, cfg, now):
    text = fetch(p["feed"])
    if text is None:
        return {"ok": False, "ongoing": [], "recent": []}
    items = parse_feed(text)
    if p.get("feed_filter"):  # 例：OpenAIの中からCodex関連だけ、Googleの中からGemini関連だけ拾う
        pat = re.compile(p["feed_filter"], re.I)
        items = [i for i in items if pat.search(i["title"] + " " + i["body"])]
    if p.get("feed_exclude"):  # 例：課金やスマホアプリだけの障害は、Claude Codeには関係ないので外す
        pat = re.compile(p["feed_exclude"], re.I)
        items = [i for i in items if not pat.search(i["title"])]
    recent_cut = now - timedelta(hours=cfg["incident_recent_hours"])
    week_cut = now - timedelta(days=7)
    ongoing, recent, week = [], [], 0
    for i in items:
        if not i["date"]:
            continue
        st = incident_state(i)
        row = {"id": i["id"], "title": i["title"], "link": i["link"],
               "date": i["date"].astimezone(JST).strftime("%m/%d %H:%M"), "state": st}
        if i["date"] >= week_cut:
            week += 1
        if st == "ongoing" and i["date"] >= recent_cut:
            ongoing.append(row)
        elif i["date"] >= recent_cut:
            recent.append(row)
    return {"ok": True, "ongoing": ongoing, "recent": recent, "week_count": week}


def hn_count(query, since_ts):
    q = urllib.parse.urlencode({
        "query": query, "tags": "(story,comment)",
        "numericFilters": f"created_at_i>{since_ts}", "hitsPerPage": 0})
    text = fetch(f"{HN_API}?{q}")
    if text is None:
        return None
    try:
        return int(json.loads(text).get("nbHits", 0))
    except Exception:  # noqa: BLE001
        return None


def check_buzz(p, cfg, now):
    """「製品名 + 不満語」の書き込み数。24時間分と、7日分÷7（ふだんの1日量）を比べる"""
    t24 = int((now - timedelta(hours=24)).timestamp())
    t7d = int((now - timedelta(days=7)).timestamp())
    day, week = 0, 0
    for term in p["buzz_terms"]:
        for w in cfg["buzz_words"]:
            a, b = hn_count(f"{term} {w}", t24), hn_count(f"{term} {w}", t7d)
            if a is None or b is None:
                return {"ok": False}
            day, week = day + a, week + b
            time.sleep(0.3)  # 相手に優しく
    avg = week / 7
    ratio = round(day / avg, 2) if avg > 0 else (None if day == 0 else 9.99)
    level = "high" if (ratio and ratio >= cfg["buzz_alert_ratio"]
                       and day >= cfg["buzz_alert_min_count"]) else "normal"
    return {"ok": True, "day": day, "avg": round(avg, 1), "ratio": ratio, "level": level}


def gh_issue_query(repo, words, since):
    """GitHubの検索式。例：repo:openai/codex is:issue created:>=… in:title degraded OR worse OR …"""
    ws = " OR ".join(f'"{w}"' if " " in w else w for w in words)
    return f"repo:{repo} is:issue created:>={since} in:title {ws}"


def check_gh_issues(p, cfg, now):
    """製品の公開リポジトリに、題名に「劣化した」系の言葉がある不具合報告が何件立ったか。
    直近7日分を取ってきて、24時間分と、7日分÷7（ふだんの1日量）を比べる。
    GitHubの検索は1回に「OR」を4つまでしか使えないので、言葉を組に分けて問い合わせ、同じ報告は1件と数える"""
    g, repo = cfg.get("gh_issues"), p.get("github_repo")
    if not g or not repo:
        return {"enabled": False}
    token = os.getenv("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    since = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t24 = now - timedelta(hours=24)
    seen, overflow = {}, 0
    for words in g["words"]:
        q = urllib.parse.urlencode({"q": gh_issue_query(repo, words, since),
                                    "sort": "created", "order": "desc", "per_page": 100})
        text = fetch(f"{GH_SEARCH_API}?{q}", headers=headers)
        try:
            data = json.loads(text)
            items = data["items"]
        except Exception:  # noqa: BLE001
            return {"enabled": True, "ok": False, "repo": repo}
        for it in items:
            seen[it["number"]] = it["created_at"]
        overflow += max(0, int(data.get("total_count", 0)) - len(items))  # 100件を超えた分（めったにない）
        time.sleep(2.5 if token else 7)  # 検索は1分あたりの回数に上限がある
    day = sum(1 for c in seen.values() if datetime.fromisoformat(c.replace("Z", "+00:00")) >= t24)
    week = len(seen) + overflow
    avg = week / 7
    ratio = round(day / avg, 2) if avg > 0 else (None if day == 0 else 9.99)
    level = "high" if (ratio and ratio >= cfg["buzz_alert_ratio"]
                       and day >= g.get("alert_min_count", 5)) else "normal"
    allw = " OR ".join(f'"{w}"' if " " in w else w for ws in g["words"] for w in ws)
    url = f"https://github.com/{repo}/issues?" + urllib.parse.urlencode(
        {"q": f"is:issue sort:created-desc in:title ({allw})"})  # 画面で報告を見るためのリンク
    return {"enabled": True, "ok": True, "repo": repo, "day": day, "avg": round(avg, 1),
            "ratio": ratio, "level": level, "url": url}


def x_query(p, cfg):
    """X用の検索式。例：(claude OR "claude code") (nerfed OR 劣化 OR ...) -is:retweet"""
    terms = " OR ".join(f'"{t}"' if " " in t else t for t in p.get("x_terms", p["buzz_terms"]))
    words = " OR ".join(w if w.isascii() else f'"{w}"' for w in cfg["x"]["words"])  # 日本語は語句のまま探す
    return f"({terms}) ({words}) -is:retweet"[:512]  # Xの検索式は512文字まで


def check_x(p, cfg, now, prev):
    """X（旧Twitter）の「劣化した」系の投稿数。1回の問い合わせで直近7日の1時間ごとの件数が取れる。
    キーが無ければ何もしない。お金がかかるので、数時間に1回だけ問い合わせる"""
    token = os.getenv("X_BEARER_TOKEN")
    if not token or not cfg.get("x"):
        return {"enabled": False}
    last = prev.get("x", {})
    hours = cfg["x"].get("interval_hours", 24)
    if last.get("checked") and now - datetime.fromisoformat(last["checked"]) < timedelta(hours=hours):
        return last  # 前回の結果をそのまま使う（問い合わせ0回＝0円）
    q = urllib.parse.urlencode({"query": x_query(p, cfg), "granularity": "hour"})
    text = fetch(f"{X_COUNTS_API}?{q}", headers={"Authorization": f"Bearer {token}"})
    try:
        rows = json.loads(text)["data"]
    except Exception:  # noqa: BLE001
        return {**last, "enabled": True, "ok": False}
    rows = sorted(rows, key=lambda r: r["start"])
    day = sum(r["tweet_count"] for r in rows[-24:])           # 直近24時間
    before = rows[:-24]
    avg = sum(r["tweet_count"] for r in before) / (len(before) / 24) if len(before) >= 24 else 0
    ratio = round(day / avg, 2) if avg > 0 else (None if day == 0 else 9.99)
    level = "high" if (ratio and ratio >= cfg["buzz_alert_ratio"]
                       and day >= cfg["x"].get("alert_min_count", 20)) else "normal"
    return {"enabled": True, "ok": True, "day": day, "avg": round(avg, 1), "ratio": ratio,
            "level": level, "checked": now.isoformat()}


def measured_label(text):
    """計測サイトのページから状態の言葉を探して、degraded / normal / baseline / unknown にする"""
    t = strip_html(text).lower()
    if re.search(r"degrad(ed|ation detected)|regress(ed|ion detected)|drop detected", t):
        return "degraded"
    if "nominal" in t:
        return "normal"
    if "collecting baseline" in t:
        return "baseline"
    return "unknown"


def check_measured(p, cfg, now, prev):
    """性能の実測（MarginLabなど）。相手に負担をかけないよう、数時間に1回だけ読みに行く"""
    m = p.get("measured") or {}
    if not m.get("enabled"):
        return {"enabled": False}
    last = prev.get("measured", {})
    hours = cfg.get("measured_interval_hours", 6)
    if last.get("checked") and now - datetime.fromisoformat(last["checked"]) < timedelta(hours=hours):
        return last  # 前回の結果をそのまま使う
    text = fetch(m["url"])
    if text is None:
        return {**last, "enabled": True, "ok": False}
    return {"enabled": True, "ok": True, "label": measured_label(text),
            "url": m["url"], "checked": now.isoformat()}


# ---------- 判定・通知 ----------
def overall(official, buzz, measured=None, xbuzz=None, ghbuzz=None):
    if official["ongoing"]:
        return "red"
    if (measured or {}).get("label") == "degraded":
        return "orange"
    if (buzz.get("level") == "high" or (xbuzz or {}).get("level") == "high"
            or (ghbuzz or {}).get("level") == "high"):
        return "yellow"
    if not official["ok"] or not buzz.get("ok"):
        return "gray"
    return "green"


def diff_events(prev, cur):
    """前回の状態と比べて、通知すべき変化だけを日本語の文にする"""
    msgs = []
    for key, c in cur.items():
        p = prev.get(key, {})
        name = c["name"]
        prev_ongoing = {i["id"] for i in p.get("official", {}).get("ongoing", [])}
        cur_ongoing = {i["id"] for i in c["official"]["ongoing"]}
        for i in c["official"]["ongoing"]:
            if i["id"] not in prev_ongoing:
                msgs.append(f"🔴 {name}：公式に障害発生「{i['title']}」({i['date']})")
        for iid in prev_ongoing - cur_ongoing:
            t = next((i["title"] for i in p["official"]["ongoing"] if i["id"] == iid), "")
            msgs.append(f"🟢 {name}：障害が解決「{t}」")
        pb, cb = p.get("buzz", {}).get("level"), c["buzz"].get("level")
        if cb == "high" and pb != "high":
            msgs.append(f"🟡 {name}：『劣化した』系の書き込みがふだんの{c['buzz']['ratio']}倍"
                        f"（24時間で{c['buzz']['day']}件、ふだん1日{c['buzz']['avg']}件）")
        if pb == "high" and cb == "normal":
            msgs.append(f"🟢 {name}：『劣化した』系の書き込みがふだんの量に戻った")
        px, cx = p.get("x", {}).get("level"), c.get("x", {}).get("level")
        if cx == "high" and px != "high":
            msgs.append(f"🟡 {name}：Xで『劣化した』系の投稿がふだんの{c['x']['ratio']}倍"
                        f"（24時間で{c['x']['day']}件、ふだん1日{c['x']['avg']}件）")
        if px == "high" and cx == "normal":
            msgs.append(f"🟢 {name}：Xの『劣化した』系の投稿がふだんの量に戻った")
        pg, cg = p.get("gh", {}).get("level"), c.get("gh", {}).get("level")
        if cg == "high" and pg != "high":
            msgs.append(f"🟡 {name}：GitHubで『劣化した』系の不具合報告がふだんの{c['gh']['ratio']}倍"
                        f"（24時間で{c['gh']['day']}件、ふだん1日{c['gh']['avg']}件）")
        if pg == "high" and cg == "normal":
            msgs.append(f"🟢 {name}：GitHubの『劣化した』系の不具合報告がふだんの量に戻った")
        pm = p.get("measured", {}).get("label")
        cm = c.get("measured", {}).get("label")
        if cm == "degraded" and pm != "degraded":
            msgs.append(f"🟠 {name}：性能の実測で劣化を検知（{c['measured'].get('url', '')}）")
        if pm == "degraded" and cm == "normal":
            msgs.append(f"🟢 {name}：性能の実測が平常に戻った（回復）")
    return msgs


# ---------- 役割ごとの判定（司令塔AIの各役に、担当AIが今ふさわしいか） ----------
CONDITION_JA = {"green": "平常", "yellow": "不満の声が急増", "orange": "実測で劣化",
                "red": "公式に障害あり", "gray": "確認できず"}
VERDICT_RANK = {"ok": 0, "watch": 1, "unknown": 1, "review": 2, "swap": 3}


def evaluate_roles(cfg, cur):
    """役割ごとに「担当AIの調子」と「向き不向き」から判定し、交代候補を選ぶ"""
    roles = cfg.get("roles", [])
    assigned = {r["name"]: r["assigned"] for r in roles}
    out = []
    for r in roles:
        a = r["assigned"]
        light = cur.get(a, {}).get("overall", "gray")
        fit = r.get("fit", {}).get(a, "○")
        avoid = assigned.get(r.get("must_differ_from", ""))  # 例：点検は実装と別のAI
        backup = None
        if avoid and avoid == a:
            verdict, why = "review", f"{r['must_differ_from']}と同じAI（自分の仕事を自分で採点してしまう）"
        elif light in ("red", "orange"):
            verdict, why = "swap", CONDITION_JA[light]
        elif light == "yellow":
            verdict, why = "watch", CONDITION_JA[light]
        elif light == "gray":
            verdict, why = "unknown", CONDITION_JA[light]
        elif fit == "△":
            verdict, why = "review", "調子は平常だが、この役には不向き寄り"
        else:
            verdict, why = "ok", "平常"
        if verdict in ("swap", "review", "watch"):
            prefer = r.get("suggested") if verdict == "review" else None  # 見直しなら提案の担当を先に
            backup = pick_backup(r, cur, exclude={a, avoid}, prefer=prefer)
        out.append({"name": r["name"], "job": r.get("job", ""), "assigned": a,
                    "assigned_name": cur.get(a, {}).get("name", a), "fit": fit,
                    "light": light, "verdict": verdict, "why": why,
                    "backup": backup, "backup_name": cur.get(backup, {}).get("name") if backup else None,
                    "suggested": r.get("suggested"),
                    "suggested_name": cur.get(r.get("suggested"), {}).get("name", r.get("suggested")),
                    "suggested_fit": r.get("fit", {}).get(r.get("suggested"), "")})
    return out


def pick_backup(role, cur, exclude, prefer=None):
    """交代候補：backups を上から見て、平常のAIを優先。なければ「声が多いだけ」のAI"""
    fit = role.get("fit", {})
    rest = sorted((k for k in cur if k not in role.get("backups", [])),
                  key=lambda k: "◎○△".find(fit.get(k, "○")))  # 候補に無いAIも、向き順で最後に見る
    order = ([prefer] if prefer else []) + role.get("backups", []) + rest
    cands = [k for k in order if k not in exclude and k in cur]
    for ok_lights in (("green",), ("yellow",)):
        for k in cands:
            if cur[k]["overall"] in ok_lights and role.get("fit", {}).get(k, "○") != "△":
                return k
    return None


def diff_roles(prev_roles, roles):
    """役割の判定が変わったときだけ通知文を作る（同じAI・同じ理由の役割は1行にまとめる）"""
    before = {r["name"]: r for r in prev_roles or []}
    groups = {}  # (種類, 担当AI, 理由, 交代候補) → 役割名のリスト
    for r in roles:
        p = before.get(r["name"])
        if p and p["verdict"] == r["verdict"] and p["assigned"] == r["assigned"]:
            continue
        if r["verdict"] in ("swap", "review"):
            kind = r["verdict"]
        elif r["verdict"] == "ok" and p and VERDICT_RANK[p["verdict"]] >= 2:
            kind = "back"
        else:
            continue
        key = (kind, r["assigned_name"], r["why"], r.get("backup_name"))
        groups.setdefault(key, []).append(r["name"])
    msgs = []
    for (kind, ai, why, alt), names in groups.items():
        head = f"{'・'.join(names)}（{ai}）"
        if kind == "swap":
            tail = f"→ 一時的に {alt} に任せるのを検討" if alt else "→ 代わりに使えるAIも今は不調"
            msgs.append(f"🔁 {head}：{why} {tail}")
        elif kind == "review":
            msgs.append(f"⚠️ {head}：{why}" + (f" → {alt} を検討" if alt else ""))
        else:
            msgs.append(f"✅ {head}：調子が戻った。そのまま任せてよい")
    return msgs

def notify(msgs, dry_run=False):
    if not msgs:
        return
    body = "\n".join(msgs)
    if dry_run:
        print("--- 通知（dry-run なので送信しない）---\n" + body)
        return
    sent = False
    if os.getenv("NTFY_TOPIC"):  # スマホの ntfy アプリで受け取る（アカウント不要）
        req = urllib.request.Request(f"https://ntfy.sh/{os.environ['NTFY_TOPIC']}",
                                     data=body.encode(), headers={"Title": "AIの波 見張り番"})
        sent |= _send(req)
    if os.getenv("DISCORD_WEBHOOK_URL"):
        req = urllib.request.Request(os.environ["DISCORD_WEBHOOK_URL"],
                                     data=json.dumps({"content": body[:1900]}).encode(),
                                     headers={"Content-Type": "application/json"})
        sent |= _send(req)
    if os.getenv("LINE_CHANNEL_TOKEN") and os.getenv("LINE_USER_ID"):  # LINE Messaging API
        req = urllib.request.Request(
            "https://api.line.me/v2/bot/message/push",
            data=json.dumps({"to": os.environ["LINE_USER_ID"],
                             "messages": [{"type": "text", "text": body[:4900]}]}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {os.environ['LINE_CHANNEL_TOKEN']}"})
        sent |= _send(req)
    repo, gh_token = os.getenv("GITHUB_REPOSITORY"), os.getenv("GITHUB_TOKEN")
    if repo and gh_token:  # GitHubに「お知らせ」（Issue）を1件書く → GitHubが持ち主にメールを送る（鍵の登録いらず）
        owner, name = repo.split("/", 1)
        today = datetime.now(JST).strftime("%m/%d")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/issues",
            data=json.dumps({"title": f"AIの波 見張り番：{today} の変化（{len(msgs)}件）",
                             "body": f"@{owner} 見張り番からのお知らせです。\n\n" + body
                                     + f"\n\nダッシュボード：https://{owner}.github.io/{name}/docs/",
                             "assignees": [owner]}).encode(),   # 持ち主を担当にすると、確実にメールが届く
            headers={"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"})
        sent |= _send(req)
    if not sent:
        print("[通知先が未設定のため画面表示のみ]\n" + body)


def _send(req):
    try:
        req.add_header("User-Agent", UA)
        urllib.request.urlopen(req, timeout=20).read()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[通知失敗] {e}", file=sys.stderr)
        return False


# ---------- ダッシュボード ----------
LIGHT = {"red": ("#d64545", "公式に障害あり"), "orange": ("#e2701f", "実測で劣化"),
         "yellow": ("#e0a400", "不満の声が急増"),
         "green": ("#2e9e5b", "平常"), "gray": ("#888", "一部取得できず")}


def render_html(cur, history, now, roles=None, am=None):
    cards = []
    for key, c in cur.items():
        color, label = LIGHT[c["overall"]]
        o, b = c["official"], c["buzz"]
        inc = "".join(f'<li><a href="{html.escape(i["link"])}">{html.escape(i["title"])}</a>'
                      f' <small>{i["date"]}</small></li>' for i in o["ongoing"]) or "<li>なし</li>"
        rec = "".join(f'<li><a href="{html.escape(i["link"])}">{html.escape(i["title"])}</a>'
                      f' <small>{i["date"]} 解決済み</small></li>' for i in o["recent"][:3])
        ratio = "—" if not b.get("ok") or b.get("ratio") is None else f'{b["ratio"]}倍'
        spark = sparkline([h.get(key) for h in history[-48:]])
        links = " ・ ".join(f'<a href="{html.escape(u)}">{html.escape(t)}</a>'
                            for t, u in c["links"].items())
        cards.append(f"""
<details class="card fold">
  <summary><span class="dot" style="background:{color}"></span><span class="h">{html.escape(c['name'])}</span>
      <span class="lbl" style="color:{color}">{label}</span></summary>
  <h3>公式の障害（進行中）</h3><ul>{inc}</ul>
  {'<h3>直近の解決済み</h3><ul>' + rec + '</ul>' if rec else ''}
  {measured_html(c.get("measured", {}))}
  <p>直近7日の公式障害件数：<b>{o.get('week_count', '—')}</b> 件</p>
  <h3>「劣化した」系の声（Hacker News）</h3>
  <p>24時間 <b>{b.get('day', '—')}</b> 件 ／ ふだん1日 {b.get('avg', '—')} 件 → <b>{ratio}</b></p>
  <div class="spark" title="ふだん比の推移（右が最新）">{spark}</div>
  {gh_html(c.get("gh", {}))}
  {x_html(c.get("x", {}))}
  <p class="links"><a href="{html.escape(c['status_page'])}">公式ステータス</a> ・ {links}</p>
</details>""")
    return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>生成AIの波 見張り番</title><style>
body{{font-family:system-ui,sans-serif;margin:0;padding:16px;background:#f6f7f9;color:#222}}
h1{{font-size:20px;margin:0 0 4px}} .upd{{color:#666;font-size:13px;margin-bottom:12px}}
.grid{{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(300px,1fr))}}
.card{{background:#fff;border-radius:10px;padding:14px;box-shadow:0 1px 3px #0001}}
h2{{font-size:17px;margin:0 0 8px;display:flex;align-items:center;gap:8px}}
.lbl{{font-size:13px;margin-left:auto}} .dot{{width:12px;height:12px;border-radius:50%}}
h3{{font-size:13px;color:#555;margin:10px 0 4px}} ul{{margin:0;padding-left:18px;font-size:14px}}
p{{font-size:14px;margin:6px 0}} .links{{font-size:12px}} small{{color:#888}}
.spark svg{{width:100%;height:36px}}
summary{{cursor:pointer;list-style:none;display:flex;align-items:center;gap:8px;font-size:17px;font-weight:700}}
summary::-webkit-details-marker{{display:none}} summary::after{{content:"▸";color:#999;font-size:14px}}
details[open]>summary::after{{content:"▾"}} details[open]>summary{{margin-bottom:8px}}
.peek{{margin-left:auto;font-size:12px;font-weight:400;color:#666}}
.now{{background:#fff;border-radius:10px;padding:10px 14px;box-shadow:0 1px 3px #0001;margin-bottom:12px}}
.now .row{{display:flex;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid #eee}}
.now .row:last-of-type{{border-bottom:none}} .now .big{{width:22px;height:22px;border-radius:50%;flex:none}}
.now .nm{{font-size:18px;font-weight:700}} .now .st{{font-size:15px;font-weight:700}} .now .why{{font-size:13px;color:#555}}
.now .foot{{font-size:13px;color:#444;border-top:1px solid #eee;padding-top:8px;margin:4px 0 0}}
.roles{{background:#fff;border-radius:10px;padding:14px;box-shadow:0 1px 3px #0001;margin-bottom:12px;overflow-x:auto}}
.roles table{{border-collapse:collapse;width:100%;font-size:14px}} .roles th,.roles td{{text-align:left;padding:6px 8px;border-bottom:1px solid #eee;white-space:nowrap}}
.roles th{{color:#555;font-weight:600;font-size:12px}}
@media (max-width:640px){{body{{padding:10px}} .roles table.st,.roles table.st tbody,.roles table.st tr,.roles table.st td{{display:block;width:auto}}
 .roles table.st tr:first-child{{display:none}} .roles table.st tr{{border-bottom:1px solid #ddd;padding:6px 0}}
 .roles table.st td{{border:none;padding:2px 0;white-space:normal}}
 .roles table.st td[data-l]::before{{content:attr(data-l) "：";color:#888;font-size:12px}}
 .roles table.st td:first-child::before{{content:none}}}} .v{{font-weight:700}} .sub{{color:#888;font-size:12px}} .note{{font-size:12px;color:#666;margin-top:12px}}
</style></head><body>
<h1>生成AIの波 見張り番</h1>
<div class="upd">最終更新 {now.astimezone(JST).strftime('%Y-%m-%d %H:%M')}（日本時間）</div>
{now_html(cur, roles or [])}
{aimap.render(am, html.escape)}
{roles_html(roles or [])}
<div class="grid">{''.join(cards)}</div>
<p class="note">赤＝公式が障害を出している／橙＝性能の実測で劣化／黄＝「劣化した」系の書き込み（Hacker News・GitHubの不具合報告、設定していればXも）がふだんの2倍以上／緑＝平常。
書き込み数は体感の目安で、性能を測ったものではありません。性能の実測はMarginLabなどのリンク先を見てください。
見出しを押すと詳しい中身が開きます（パソコンなど広い画面では最初から開いています）。</p>
<script>if(innerWidth>700)document.querySelectorAll("details.fold").forEach(function(d){{d.open=true}})</script>
</body></html>"""


def why_line(c):
    """いちばん上の要約に出す「一言」"""
    o, m = c["official"], c.get("measured", {})
    if o["ongoing"]:
        n = len(o["ongoing"])
        return f"公式に障害：{o['ongoing'][0]['title']}" + (f"（ほか{n - 1}件）" if n > 1 else "")
    if m.get("label") == "degraded":
        return "性能の実測で劣化を検知"
    for key, what in (("buzz", "Hacker Newsの「劣化した」声"), ("gh", "GitHubの「劣化した」報告"),
                      ("x", "Xの「劣化した」投稿")):
        b = c.get(key) or {}
        if b.get("level") == "high":
            return f"{what}がふだんの{b['ratio']}倍（24時間で{b['day']}件）"
    if c["overall"] == "gray":
        return "一部の情報を取れなかった"
    return "いつもどおり"


def now_html(cur, roles):
    """スマホでも一目で分かる「今の様子」。3社の色と一言、担当の交代があればそれも"""
    rows = []
    for c in cur.values():
        color, label = LIGHT[c["overall"]]
        rows.append(f'<div class="row"><span class="big" style="background:{color}"></span><div>'
                    f'<div><span class="nm">{html.escape(c["name"])}</span>　'
                    f'<span class="st" style="color:{color}">{label}</span></div>'
                    f'<div class="why">{html.escape(why_line(c))}</div></div></div>')
    bad = [r for r in roles if r["verdict"] in ("review", "swap")]
    if bad:
        foot = "担当：" + "、".join(
            f'{html.escape(r["name"])}は{VERDICT_JA[r["verdict"]][1]}'
            + (f'（{html.escape(r["backup_name"])}へ）' if r.get("backup_name") else "") for r in bad[:3])
        foot += f"　ほか{len(bad) - 3}件" if len(bad) > 3 else ""
    else:
        foot = "担当：すべて今のままでよい"
    return f'<section class="now">{"".join(rows)}<p class="foot">{foot}</p></section>'


VERDICT_JA = {"ok": ("#2e9e5b", "適任"), "watch": ("#e0a400", "注意（様子見）"),
              "review": ("#e2701f", "見直し"), "swap": ("#d64545", "交代を検討"),
              "unknown": ("#888", "確認できず")}


def roles_html(roles):
    if not roles:
        return ""
    rows = []
    for r in roles:
        vc, vl = VERDICT_JA[r["verdict"]]
        lc = LIGHT.get(r["light"], ("#888", ""))[0]
        alt = html.escape(r["backup_name"]) if r.get("backup_name") else "—"
        why = "" if r["verdict"] == "ok" else f'<br><span class=sub>{html.escape(r["why"])}</span>'
        sug = "" if r.get("suggested") == r["assigned"] else \
            f'<br><span class="sub">提案：{html.escape(r["suggested_name"])} {r["suggested_fit"]}</span>'
        rows.append(f"<tr><td><b>{html.escape(r['name'])}</b><br><span class=sub>{html.escape(r['job'])}</span></td>"
                    f"<td data-l='担当（向き）'>{html.escape(r['assigned_name'])} {r['fit']}{sug}</td>"
                    f'<td data-l="担当の調子"><span class="dot" style="display:inline-block;background:{lc}"></span> {CONDITION_JA[r["light"]]}</td>'
                    f'<td data-l="判定" class="v" style="color:{vc}">{vl}{why}</td>'
                    f"<td data-l='交代するなら'>{alt}</td></tr>")
    bad = sum(1 for r in roles if r["verdict"] in ("review", "swap"))
    peek = f"見直し・交代 {bad}件" if bad else "すべて適任"
    return ('<details class="roles fold"><summary><span class="h">役割ごとの担当AIと調子</span>'
            f'<span class="peek">{peek}</span></summary><table class="st">'
            "<tr><th>役割</th><th>担当（向き）</th><th>担当の調子</th><th>判定</th><th>交代するなら</th></tr>"
            + "".join(rows) + "</table><p class=sub>向き：◎向いている ○使える △不向き寄り（提案）。"
            "担当は config.json の roles で変えられます。</p></details>")


MEASURED_JA = {"degraded": "劣化を検知", "normal": "平常（Nominal）",
               "baseline": "基準データ収集中（判定お休み中）", "unknown": "読み取れず"}


def measured_html(m):
    if not m.get("enabled"):
        return ""
    label = MEASURED_JA.get(m.get("label"), "未取得")
    return f'<h3>性能の実測（MarginLab）</h3><p><b>{label}</b></p>'



def gh_html(g):
    if not g.get("enabled"):
        return ""
    head = f'<h3>「劣化した」系の不具合報告（GitHub・{html.escape(g.get("repo", ""))}）</h3>'
    if not g.get("ok"):
        return head + "<p>取得できず</p>"
    r = "—" if g.get("ratio") is None else f'{g["ratio"]}倍'
    return (head + f'<p>24時間 <b>{g["day"]}</b> 件 ／ ふだん1日 {g["avg"]} 件 → <b>{r}</b>'
            f' <small><a href="{html.escape(g["url"])}">報告を見る</a></small></p>')


def x_html(x):
    if not x.get("enabled"):
        return ""
    if not x.get("ok"):
        return '<h3>「劣化した」系の声（X・日本語含む）</h3><p>取得できず</p>'
    r = "—" if x.get("ratio") is None else f'{x["ratio"]}倍'
    return (f'<h3>「劣化した」系の声（X・日本語含む）</h3>'
            f'<p>24時間 <b>{x["day"]}</b> 件 ／ ふだん1日 {x["avg"]} 件 → <b>{r}</b></p>')


def sparkline(vals):
    vals = [v if isinstance(v, (int, float)) else None for v in vals]
    pts = [(i, v) for i, v in enumerate(vals) if v is not None]
    if len(pts) < 2:
        return "<small>データがたまると推移が出ます</small>"
    top = max(3.0, max(v for _, v in pts))
    n = max(len(vals) - 1, 1)
    xy = " ".join(f"{i / n * 100:.1f},{36 - v / top * 34:.1f}" for i, v in pts)
    base = 36 - 1 / top * 34
    return (f'<svg viewBox="0 0 100 36" preserveAspectRatio="none">'
            f'<line x1="0" y1="{base:.1f}" x2="100" y2="{base:.1f}" stroke="#ccc" stroke-dasharray="2"/>'
            f'<polyline fill="none" stroke="#3a6fd8" stroke-width="1.5" points="{xy}"/></svg>')


# ---------- 本体 ----------
def main():
    dry_run = "--dry-run" in sys.argv
    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
    state_path = BASE / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    prev, history = state.get("current", {}), state.get("history", [])
    now = datetime.now(timezone.utc)

    cur = {}
    for p in cfg["products"]:
        official = check_official(p, cfg, now)
        buzz = check_buzz(p, cfg, now)
        measured = check_measured(p, cfg, now, prev.get(p["key"], {}))
        xbuzz = check_x(p, cfg, now, prev.get(p["key"], {}))
        ghbuzz = check_gh_issues(p, cfg, now)
        cur[p["key"]] = {"name": p["name"], "status_page": p["status_page"],
                         "links": p.get("links", {}), "official": official,
                         "buzz": buzz, "measured": measured, "x": xbuzz, "gh": ghbuzz,
                         "overall": overall(official, buzz, measured, xbuzz, ghbuzz)}

    # AI地図：Exbrain（非公開）の担当表と片付けの状態を読み、担当は担当表にそろえる
    ex = aimap.check_exbrain(cfg, cfg.get("roles", []), now)
    aligned = aimap.align_roles(cfg, ex)
    if aligned:   # 見張り番側の担当（config.json の assigned）を担当表に合わせて保存
        raw = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
        for r in raw.get("roles", []):
            r["assigned"] = next(x["assigned"] for x in cfg["roles"] if x["name"] == r["name"])
        (BASE / "config.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    roles = evaluate_roles(cfg, cur)

    am_prev = state.get("aimap", {})
    mcfg = cfg.get("aimap", {})
    last = am_prev.get("models_checked")
    if not last or now - datetime.fromisoformat(last) >= timedelta(hours=mcfg.get("models_interval_hours", 6)):
        models, model_events = aimap.check_models(mcfg, fetch, am_prev.get("models", {}),
                                                  now.astimezone(JST).date().isoformat())
        checked = now.isoformat()
    else:
        models, model_events, checked = am_prev.get("models", {}), [], last
    am = aimap.build(cfg, cur, roles, ex, models, aligned, now)

    msgs = (diff_events(prev, cur) + diff_roles(state.get("roles"), roles) + model_events
            + aimap.diff_exbrain(am_prev.get("exbrain"), am["exbrain"]))
    if cfg.get("notify_test"):   # 通知が届くかの確認用。1回送ったら自動で false に戻す
        msgs = ["🧪 テスト：見張り番のお知らせメールが届くかの確認です。返事はいりません。"] + msgs
        if not dry_run:
            raw = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
            raw["notify_test"] = False
            (BASE / "config.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    notify(msgs, dry_run)

    history.append({"t": now.isoformat(), **{k: v["buzz"].get("ratio") for k, v in cur.items()}})
    history = history[-1000:]  # 記録は最新1000回分まで残す
    state_path.write_text(json.dumps({"current": cur, "roles": roles, "history": history,
                                      "aimap": {"models": models, "models_checked": checked,
                                                "exbrain": {"light": am["exbrain"]["light"],
                                                            "why": am["exbrain"]["why"]}}},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    (BASE / "docs").mkdir(exist_ok=True)
    (BASE / "docs" / "index.html").write_text(render_html(cur, history, now, roles, am), encoding="utf-8")
    (BASE / "docs" / "data.json").write_text(
        json.dumps({"updated": now.isoformat(), "products": cur, "roles": roles, "aimap": am},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    # ログは公開されるので、Exbrain については色だけを出す
    print("完了:", {k: v["overall"] for k, v in cur.items()},
          {r["name"]: r["verdict"] for r in roles},
          "担当表:", am["table"]["light"], "Exbrain:", am["exbrain"]["light"],
          "モデル:", {k: [m["name"] for m in v.get("models", [])] for k, v in models.items()})


if __name__ == "__main__":
    main()
