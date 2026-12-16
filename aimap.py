"""
AI地図：ダッシュボードの一番上に出す「全体が1枚で分かる」欄を作る部品

  1. AIごとの今のモデル名と、変わった日（各社の公式ページから自動で拾う。キー・課金なし）
  2. 担当表（Exbrain の 99_System/担当表.md）の今の割り当て
  3. 見張り番の判定と、入れ替え案（承認待ち）があるか
  4. Exbrain の毎晩の片付けが成功したか、最後にそろった日時

Exbrain は非公開リポジトリなので、Secrets の EXBRAIN_READ_TOKEN（読むだけの鍵）があるときだけ読む。
この見張り番は公開リポジトリなので、Exbrain から外に出すのは「状態」だけにする：
  - 読むのは 担当表.md・動かす場所.txt・承認待ち.md の3つと、毎晩の片付けの実行記録だけ
  - 画面とログに出すのは、担当（AIの名前）・件数・成功/失敗・日時だけ。本文や日記は出さない
"""
import base64
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
AI_KEYS = ("claude_code", "codex", "gemini")
STALE_HOURS = 36   # クラウドで片付けているのに、これより長く成功が無ければ赤


# ---------- 1. 今のモデル ----------
def _ver(s):
    return tuple(int(x) for x in re.findall(r"\d+", s))


def parse_claude(text):
    """公式のモデル一覧（Markdown）から、Fable・Opus・Sonnet・Haiku の一番新しい版を拾う"""
    best = {}
    for fam, major, minor in re.findall(r"claude-(fable|opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?(?![\d.])", text):
        v = (int(major), int(minor or 0))
        if v > best.get(fam, (0, 0)):
            best[fam] = v
    order = ["fable", "opus", "sonnet", "haiku"]
    return [{"family": f, "name": f"{f.capitalize()} {v[0]}" + (f".{v[1]}" if v[1] else "")}
            for f, v in sorted(best.items(), key=lambda kv: order.index(kv[0]))]


SKIP_WORDS = {"The", "And", "In", "On", "Is", "For", "With", "To", "Now", "Model", "Models", "As", "By", "Was", "Are"}


def parse_codex(text):
    """Codex の更新履歴から「標準のモデル」と、系統ごと（Sol・Astraなど）の一番新しい版を拾う"""
    text = re.sub(r"\s+", " ", text)
    default = re.search(r"(GPT-\d+(?:\.\d+)?(?: [A-Z][a-z]+)?) is now the default", text)
    best = {}
    for ver, fam in re.findall(r"GPT-(\d+(?:\.\d+)?) ([A-Z][a-z]{2,10})\b", text):
        if fam in SKIP_WORDS:
            continue
        if _ver(ver) > _ver(best.get(fam, "0")):
            best[fam] = ver
    out = []
    if default:
        out.append({"family": "default", "name": default.group(1), "label": "Codexの標準"})
    for fam, ver in sorted(best.items(), key=lambda kv: _ver(kv[1]), reverse=True)[:3]:
        name = f"GPT-{ver} {fam}"
        if default and name == default.group(1):
            continue                     # 標準のモデルと同じなら2回は出さない
        out.append({"family": fam.lower(), "name": name})
    return out


GEMINI_SKIP = ("tts", "live", "image", "transcribe", "embedding", "robotics", "preview",
               "exp", "audio", "translate", "computer", "banana", "omni")


def parse_gemini(text):
    """Gemini API のモデル一覧から、文章向けモデルの系統ごと（Flash・Pro など）の一番新しい版を拾う
    版は「4」「3.8」の形だけ（ページ内リンクの gemini-25-flash のような点の抜けた書き方は数えない）"""
    best = {}
    for ver, fam in re.findall(r"\bgemini-(\d(?:\.\d{1,2})?)-([a-z]+(?:-[a-z]+)*)\b", text):
        if any(w in fam for w in GEMINI_SKIP):
            continue
        if _ver(ver) > _ver(best.get(fam, "0")):
            best[fam] = ver
    top = sorted(best.items(), key=lambda kv: _ver(kv[1]), reverse=True)[:3]
    return [{"family": fam, "name": f"Gemini {ver} " + "-".join(w.capitalize() for w in fam.split("-"))}
            for fam, ver in top]


PARSERS = {"claude": parse_claude, "codex": parse_codex, "gemini": parse_gemini}


def check_models(cfg, fetch, prev, today):
    """モデル名を拾い、前回と比べて「変わった日」を付ける。取れなかったら前回の値を残す"""
    out, events = {}, []
    for key, src in cfg.get("models", {}).items():
        if key.startswith("_"):
            continue
        before = {m["family"]: m for m in (prev.get(key) or {}).get("models", [])}
        text = None
        for url in src["urls"]:
            text = fetch(url)
            if text:
                break
        found = PARSERS[src["parser"]](text) if text else []
        if not found:
            out[key] = {"ok": False, "models": list(before.values()), "source": src["urls"][0]}
            continue
        models = []
        for m in found:
            old = before.get(m["family"])
            if old and old["name"] == m["name"]:
                m["since"], m["first"] = old.get("since", today), old.get("first", False)
            elif old:
                m["since"], m["first"] = today, False
                events.append(f"🆕 {src['label']}：{m.get('label', '')}{'が' if m.get('label') else ''}"
                              f"{m['name']} に変わった（前は {old['name']}）")
            else:
                m["since"], m["first"] = today, not before  # 初回は「記録開始」の日
            models.append(m)
        out[key] = {"ok": True, "models": models, "source": src["urls"][0]}
    return out, events


# ---------- 2〜4. Exbrain（非公開）を読む ----------
def _gh(path, token):
    """GitHub API を読むだけの鍵で呼ぶ。失敗したら None（中身はログに出さない）"""
    try:
        req = urllib.request.Request("https://api.github.com/" + path, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "User-Agent": "ai-wave-watch", "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", "")
        print(f"[Exbrain] 読めなかった（{code or type(e).__name__}）", file=sys.stderr)
        return None


def _file(repo, branch, path, token):
    j = _gh(f"repos/{repo}/contents/{urllib.parse.quote(path)}?ref={branch}", token)
    if not j or "content" not in j:
        return None
    return base64.b64decode(j["content"]).decode("utf-8", errors="replace")


def parse_table(text):
    """担当表の「| 役 | 担当AI |」の表だけを読む（ほかの行は読まない）"""
    roles = {}
    for name, ai in re.findall(r"^\|\s*([^|\-\s][^|]*?)\s*\|\s*([a-z_]+)\s*\|\s*$", text or "", re.M):
        if name not in ("役",):
            roles[name] = ai
    return roles


def check_table(roles, cfg_roles):
    """担当表の書き方の点検。問題を日本語のリストで返す（空なら問題なし）"""
    problems = []
    for name, ai in roles.items():
        if ai not in AI_KEYS:
            problems.append(f"{name}の担当「{ai}」が codex / claude_code / gemini のどれでもない")
    for r in cfg_roles:
        if r["name"] not in roles:
            problems.append(f"{r['name']}が担当表に無い")
        other = r.get("must_differ_from")
        if other and roles.get(r["name"]) and roles.get(r["name"]) == roles.get(other):
            problems.append(f"{r['name']}と{other}が同じAI（自分の仕事を自分で採点してしまう）")
    return problems


def nightly_status(repo, token, now):
    """毎晩の片付け（exbrain-nightly）の実行記録。成功・失敗と、片付けが本当に動いた日時だけを返す"""
    runs = _gh(f"repos/{repo}/actions/workflows/exbrain-nightly.yml/runs?per_page=5", token)
    if runs is None:
        return {"ok": False}
    runs = runs.get("workflow_runs", [])
    if not runs:
        return {"ok": True, "last": None, "last_tidy": None}
    last = runs[0]
    last_tidy = None
    for run in runs:
        if run.get("conclusion") != "success":
            continue
        jobs = _gh(f"repos/{repo}/actions/runs/{run['id']}/jobs", token) or {}
        steps = [s for j in jobs.get("jobs", []) for s in j.get("steps", [])]
        if any(s.get("name") == "片付け" and s.get("conclusion") == "success" for s in steps):
            last_tidy = run.get("updated_at")
            break
    return {"ok": True, "last": {"status": last.get("status"), "conclusion": last.get("conclusion"),
                                 "at": last.get("updated_at")}, "last_tidy": last_tidy}


def check_exbrain(cfg, cfg_roles, now, token=None):
    ex = cfg.get("exbrain", {})
    token = token if token is not None else os.environ.get("EXBRAIN_READ_TOKEN", "")
    if not token or not ex.get("repo"):
        return {"connected": False}
    repo, branch, vault = ex["repo"], ex.get("branch", "master"), ex.get("vault", "exbrain")
    out = {"connected": True}

    table = _file(repo, branch, f"{vault}/99_System/担当表.md", token)
    if table is None:
        out["table"] = {"ok": False}
    else:
        roles = parse_table(table)
        out["table"] = {"ok": bool(roles), "roles": roles, "problems": check_table(roles, cfg_roles)}

    place = _file(repo, branch, f"{vault}/99_System/動かす場所.txt", token) or ""
    out["mode"] = "cloud" if "クラウド" in place or "cloud" in place.lower() else (
        "pc" if re.search(r"\bPC\b|パソコン", place, re.I) else "unknown")

    waiting = _file(repo, branch, f"{vault}/80_承認待ち/承認待ち.md", token)
    out["proposals"] = None if waiting is None else sum(
        1 for line in waiting.splitlines() if "担当入れ替え" in line and "- [ ]" in line)

    n = nightly_status(repo, token, now)
    out["nightly"] = n
    if out["mode"] == "pc":   # PCで片付ける設定のときは、保管庫が最後に更新された日時を代わりに見る
        commits = _gh(f"repos/{repo}/commits?sha={branch}&per_page=1", token)
        if commits:
            out["last_update"] = commits[0].get("commit", {}).get("committer", {}).get("date")
    return out


def exbrain_light(ex, now):
    """Exbrain 欄の色と説明。赤＝片付けが失敗／止まっている"""
    if not ex.get("connected"):
        return "gray", "未接続（読むだけの鍵 EXBRAIN_READ_TOKEN が未登録）"
    n = ex.get("nightly", {})
    if not n.get("ok"):
        return "gray", "実行記録を読めなかった"
    last = n.get("last")
    if last and last.get("conclusion") == "failure":
        return "red", "毎晩の片付けが失敗した"
    if ex.get("mode") == "cloud":
        tidy = n.get("last_tidy")
        if not tidy or now - datetime.fromisoformat(tidy.replace("Z", "+00:00")) > timedelta(hours=STALE_HOURS):
            return "red", f"{STALE_HOURS}時間以上、片付けが成功していない"
        return "green", "片付けは成功"
    if ex.get("mode") == "pc":
        return "green", "PCで片付ける設定（クラウドからは保管庫の更新日時だけ見る）"
    return "gray", "動かす場所が読めなかった"


def table_light(ex):
    if not ex.get("connected"):
        return "gray", "未接続（見張り番の設定の担当で判定中）"
    t = ex.get("table", {})
    if not t.get("ok"):
        return "red", "担当表を読めなかった（見張り番の設定の担当で判定中）"
    if t.get("problems"):
        return "red", "担当表の書き方に問題：" + "／".join(t["problems"])
    return "green", "担当表どおり"


def align_roles(cfg, ex):
    """担当表が正しく読めたら、見張り番側の担当（config.json の assigned）を担当表にそろえる。
    変えた役割を返す。担当表に問題があるときは何も変えない（赤で知らせる）"""
    t = ex.get("table", {})
    if not ex.get("connected") or not t.get("ok") or t.get("problems"):
        return []
    changed = []
    for r in cfg.get("roles", []):
        mine = t["roles"].get(r["name"])
        if mine and r.get("assigned") != mine:
            changed.append(f"{r['name']}：{r.get('assigned')}→{mine}")
            r["assigned"] = mine
    return changed


def diff_exbrain(prev, cur):
    """片付けの失敗・回復だけを通知する"""
    before, after = (prev or {}).get("light"), (cur or {}).get("light")
    if before == after or before is None:
        return []
    if after == "red":
        return [f"🔴 Exbrain：{cur.get('why')}"]
    if before == "red" and after == "green":
        return ["🟢 Exbrain：毎晩の片付けが戻った"]
    return []


def build(cfg, cur_products, roles, ex, models, aligned, now):
    """画面と data.json に出す「AI地図」をまとめる（状態だけ。Exbrain の中身は入れない）"""
    t_light, t_why = table_light(ex)
    e_light, e_why = exbrain_light(ex, now)
    by_ai = {}
    for r in roles:
        by_ai.setdefault(r["assigned"], []).append(r)
    rank = {"ok": 0, "unknown": 1, "watch": 1, "review": 2, "swap": 3}
    ais = []
    for key, label in (("claude_code", "Claude"), ("codex", "ChatGPT / Codex"), ("gemini", "Gemini")):
        p = cur_products.get(key, {})
        mine = by_ai.get(key, [])
        worst = max((r["verdict"] for r in mine), key=lambda v: rank.get(v, 0), default=None)
        m = models.get({"claude_code": "claude", "codex": "codex", "gemini": "gemini"}[key], {})
        ais.append({"key": key, "label": label, "overall": p.get("overall", "gray"),
                    "models": m.get("models", []), "models_ok": m.get("ok", False),
                    "roles": [r["name"] for r in mine], "worst": worst})
    t = ex.get("table", {})
    n = ex.get("nightly", {}) if ex.get("connected") else {}
    swaps = [r["name"] for r in roles if r["verdict"] in ("swap", "review")]
    return {
        "ais": ais,
        "table": {"light": t_light, "why": t_why, "aligned": aligned,
                  "source": "担当表" if ex.get("connected") and t.get("ok") and not t.get("problems") else "見張り番の設定"},
        "proposals": {"waiting": ex.get("proposals"), "suggest": swaps},
        "exbrain": {"light": e_light, "why": e_why, "mode": ex.get("mode"),
                    "last_run": (n.get("last") or {}).get("at"),
                    "last_result": (n.get("last") or {}).get("conclusion"),
                    "last_tidy": n.get("last_tidy"), "last_update": ex.get("last_update")},
    }


# ---------- 画面 ----------
COLORS = {"red": "#d64545", "orange": "#e2701f", "yellow": "#e0a400", "green": "#2e9e5b", "gray": "#888"}
OVERALL_JA = {"red": "公式に障害", "orange": "実測で劣化", "yellow": "注意（声が急増）",
              "green": "良い", "gray": "確認できず"}
WORST_JA = {"ok": "役はそのままでよい", "watch": "様子見", "unknown": "確認できず",
            "review": "見直しをすすめる", "swap": "交代をすすめる"}


def _jst(iso, fmt="%m/%d %H:%M"):
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(JST).strftime(fmt)
    except ValueError:
        return iso


def _day(d):
    return f"{int(d[5:7])}/{int(d[8:10])}" if d and len(d) >= 10 else "—"


def render(am, esc):
    """AI地図の HTML。esc は html.escape"""
    if not am:
        return ""
    rows = []
    for a in am["ais"]:
        if a["models"]:
            ms = "<br>".join(
                f"{esc(m.get('label', ''))}{'：' if m.get('label') else ''}<b>{esc(m['name'])}</b>"
                f" <span class='sub'>{'記録開始 ' if m.get('first') else ''}{_day(m.get('since'))}</span>"
                for m in a["models"])
        else:
            ms = "<span class='sub'>まだ取れていない</span>"
        if not a["models_ok"] and a["models"]:
            ms += "<br><span class='sub'>（今回は公式ページを読めず、前回の値）</span>"
        c = COLORS.get(a["overall"], "#888")
        cond = f"<span class='v' style='color:{c}'>{OVERALL_JA.get(a['overall'], '—')}</span>"
        if a["worst"] and a["worst"] != "ok":
            cond += f"<br><span class='sub'>{WORST_JA.get(a['worst'], '')}</span>"
        roles = "・".join(esc(r) for r in a["roles"]) or "<span class='sub'>なし</span>"
        rows.append(f"<tr><td data-l='AI'><b>{esc(a['label'])}</b></td><td data-l='今のモデル'>{ms}</td>"
                    f"<td data-l='担当している役'>{roles}</td><td data-l='調子'>{cond}</td></tr>")

    t, p, e = am["table"], am["proposals"], am["exbrain"]
    def badge(light, text):
        return f"<span class='v' style='color:{COLORS.get(light, '#888')}'>●</span> {esc(text)}"
    table_line = badge(t["light"], t["why"])
    if t.get("aligned"):
        table_line += f"<br><span class='sub'>担当表が変わっていたので、見張り番の担当をそろえた：{esc('、'.join(t['aligned']))}</span>"
    if p.get("waiting") is None:
        prop = "承認待ちは読めていない"
    else:
        prop = f"承認待ちの入れ替え案 {p['waiting']}件" if p["waiting"] else "承認待ちの入れ替え案はなし"
    prop += "　／　見張り番のすすめ：" + ("・".join(p["suggest"]) + "の見直し・交代" if p["suggest"] else "なし")
    if e.get("mode") == "pc":
        ex_detail = f"最後に保管庫が更新された：{_jst(e.get('last_update'))}"
    else:
        result = {"success": "成功", "failure": "失敗", "cancelled": "中止"}.get(e.get("last_result"), e.get("last_result") or "—")
        ex_detail = f"最後の片付け：{_jst(e.get('last_run'))} {result}　／　最後にそろった：{_jst(e.get('last_tidy'))}"
    return f"""
<details class="roles aimap fold">
  <summary><span class="h">AI地図</span><span class="peek">担当表 {badge(t["light"], "")}　Exbrain {badge(e["light"], "")}</span></summary>
  <table class="st"><tr><th>AI</th><th>今のモデル（変わった日）</th><th>担当している役</th><th>調子</th></tr>{''.join(rows)}</table>
  <p>担当表：{table_line}</p>
  <p>入れ替え：{esc(prop)}</p>
  <p>Exbrain：{badge(e['light'], e['why'])}<br><span class="sub">{esc(ex_detail)}</span></p>
</details>"""
