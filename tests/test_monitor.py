"""ネットにつながなくても動作確認できるテスト。  python -I tests/test_monitor.py  で実行"""
import json
import shutil
import sys
import tempfile
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
work = Path(tempfile.mkdtemp())
shutil.copy(SRC / "monitor.py", work)
shutil.copy(SRC / "aimap.py", work)
cfg = json.loads((SRC / "config.json").read_text(encoding="utf-8"))
for p in cfg["products"]:
    p["measured"]["enabled"] = True          # テストでは実測も有効にする
cfg["measured_interval_hours"] = 0           # 毎回読みに行く
cfg["x"]["interval_hours"] = 0               # Xも毎回数える
for r in cfg["roles"]:                        # 役割のテストは「点検＝Claude Code、ほかはCodex」の前提で書いてある
    r["assigned"] = "claude_code" if r["name"] == "点検" else "codex"
import os  # noqa: E402
os.environ["X_BEARER_TOKEN"] = "dummy-for-test"   # 本物のキーではない
(work / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
sys.path.insert(0, str(work))
import monitor  # noqa: E402

now = datetime.now(timezone.utc)
rfc, iso = format_datetime, (lambda d: d.isoformat())


def rss(items):
    body = "".join(f"<item><title>{t}</title><pubDate>{rfc(now - timedelta(hours=h))}</pubDate>"
                   f"<link>https://example.com/{g}</link><guid>{g}</guid>"
                   f"<description>{d}</description></item>" for g, t, h, d in items)
    return f'<rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


S = {  # シナリオごとに差し替える「相手側のデータ」
    "claude": rss([("a1", "Elevated errors on Claude Code", 1,
                    "&lt;strong&gt;Investigating&lt;/strong&gt; - looking"),
                   ("a2", "Degraded performance for Opus", 20,
                    "&lt;strong&gt;Resolved&lt;/strong&gt; - fixed. &lt;strong&gt;Monitoring&lt;/strong&gt;"),
                   ("a3", "Some users unable to make purchases in the Claude iOS app", 2,
                    "Investigating")]),
    "openai": rss([("b1", "Elevated errors with ChatGPT conversations", 1, "Status: Investigating"),
                   ("b2", "Intermittent errors starting Codex Cloud tasks", 5, "&lt;b&gt;Status: Resolved&lt;/b&gt;")]),
    "google": f"""<feed xmlns="http://www.w3.org/2005/Atom"><title>g</title>
<entry><id>g1</id><title>UPDATE: Gemini API elevated latency</title><updated>{iso(now - timedelta(hours=2))}</updated>
<link href="https://example.com/g1"/><content type="html">We are investigating.</content></entry>
<entry><id>g2</id><title>UPDATE: BigQuery issue</title><updated>{iso(now - timedelta(hours=3))}</updated>
<link href="https://example.com/g2"/><content type="html">investigating</content></entry></feed>""",
    "marginlab": "<div>Status</div><span>Nominal</span>",
    "spike": "",
    "xspike": "",
    "ghspike": "",
}
x_queries = []
gh_queries = []


def gh_search(url):
    """GitHubの検索の答え。ふだんは7日で7件（1日1件）。急増中は直近24時間に6件足す"""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
    gh_queries.append(q)
    assert q.startswith("repo:") and "is:issue" in q and "in:title" in q
    items = [{"number": n, "created_at": iso(now - timedelta(days=n % 7, hours=30))} for n in range(7)]
    if "nerfed" in q:                                   # 2組目の言葉で同じ報告が出ても1件と数える
        if S["ghspike"] and S["ghspike"] in q:
            items += [{"number": 100 + n, "created_at": iso(now - timedelta(hours=2))} for n in range(6)]
    else:
        items = items[:3]
    return json.dumps({"total_count": len(items), "items": items})


def x_counts(spike):
    """直近7日・1時間ごとの件数（ふだん1時間1件。急増中は直近24時間だけ1時間5件）"""
    rows = []
    for h in range(168, 0, -1):
        start = now - timedelta(hours=h)
        rows.append({"start": iso(start), "end": iso(start + timedelta(hours=1)),
                     "tweet_count": 5 if (spike and h <= 24) else 1})
    return json.dumps({"data": rows, "meta": {"total_tweet_count": sum(r["tweet_count"] for r in rows)}})


def fake_fetch(url, timeout=20, headers=None):
    if "platform.claude.com" in url or "learn.chatgpt.com" in url or "ai.google.dev" in url:
        return None                          # モデル名の読み取りは tests/test_aimap.py で確かめる
    if "api.x.com" in url:
        assert headers and headers["Authorization"] == "Bearer dummy-for-test"
        x_queries.append(url)
        return x_counts(S["xspike"] and S["xspike"] in url)
    if "claude.com" in url:
        return S["claude"]
    if "openai.com" in url:
        return S["openai"]
    if "cloud.google.com" in url:
        return S["google"]
    if "marginlab.ai" in url:
        return S["marginlab"] if "codex" in url else "<span>Nominal</span>"
    if "api.github.com/search/issues" in url:
        return gh_search(url)
    if "hn.algolia.com" in url:
        since = int(url.split("created_at_i%3E")[1].split("&")[0])
        is_day = since > (now - timedelta(days=2)).timestamp()
        spike = S["spike"] and S["spike"] in url
        return json.dumps({"nbHits": (6 if spike else 1) if is_day else 7})
    raise AssertionError(url)


monitor.fetch = fake_fetch
monitor.time.sleep = lambda s: None
monitor.BASE = work
sys.argv = ["x", "--dry-run"]
sent = []
monitor.notify = lambda msgs, dry_run=False: sent.extend(msgs)


def run():
    sent.clear()
    monitor.main()
    full = json.loads((work / "state.json").read_text(encoding="utf-8"))
    global roles
    roles = {r["name"]: r for r in full["roles"]}
    return full["current"]


roles = {}


# 1回目：Claude Codeに障害、Geminiに障害、Codexは解決済みのみ
st = run()
assert [i["id"] for i in st["claude_code"]["official"]["ongoing"]] == ["a1"], st["claude_code"]
assert all("purchases" not in i["title"] for i in st["claude_code"]["official"]["ongoing"])  # 課金系は除外
assert st["claude_code"]["official"]["recent"][0]["state"] == "resolved"   # 題名Degradedでも本文Resolved
assert st["codex"]["overall"] == "green"                                     # ChatGPTだけの障害は拾わない
assert [i["id"] for i in st["codex"]["official"]["recent"]] == ["b2"]
assert [i["id"] for i in st["gemini"]["official"]["ongoing"]] == ["g1"]      # BigQueryは拾わない
assert st["codex"]["buzz"]["ratio"] == 1.0                                   # 4語×1件 ÷ (4語×7件/7)
assert st["codex"]["gh"]["day"] == 0 and st["codex"]["gh"]["avg"] == 1.0     # 2組で重なった報告は1件
assert any("repo:openai/codex " in q for q in gh_queries) and any("google-gemini/gemini-cli" in q for q in gh_queries)
assert st["codex"]["measured"]["label"] == "normal"
assert any("Claude Code：公式に障害発生" in m for m in sent) and any("Gemini：公式に障害発生" in m for m in sent)
# 役割：司令塔（Codex）は平常で適任。点検（Claude Code）は障害中で、代わりのGeminiも障害中
assert roles["司令塔"]["verdict"] == "ok"
assert roles["点検"]["verdict"] == "swap" and roles["点検"]["backup"] is None
assert any("点検（Claude Code）：公式に障害あり → 代わりに使えるAIも今は不調" in m for m in sent)

# 2回目：Claude Codeの障害が解決／Codexの実測が劣化／Geminiの声が急増
S["claude"] = S["claude"].replace("Investigating&lt;/strong&gt; - looking", "Resolved&lt;/strong&gt; - ok")
S["marginlab"] = "<span>Degradation detected</span>"
S["spike"] = "gemini"
S["xspike"] = "codex"
S["ghspike"] = "google-gemini/gemini-cli"
st = run()
print("\n".join(sent))
assert any("Claude Code：障害が解決" in m for m in sent)
assert any("Codex：性能の実測で劣化を検知" in m for m in sent) and st["codex"]["overall"] == "orange"
assert any("Gemini：『劣化した』系の書き込みがふだんの" in m for m in sent)
assert any("Codex：Xで『劣化した』系の投稿がふだんの5.0倍（24時間で120件、ふだん1日24.0件）" in m for m in sent)
assert st["claude_code"]["x"]["ratio"] == 1.0
assert any("Gemini：GitHubで『劣化した』系の不具合報告がふだんの" in m and "24時間で6件" in m for m in sent)
ok = {"ok": True, "ongoing": []}
assert monitor.overall(ok, {"ok": True}, None, None, {"level": "high"}) == "yellow"  # GitHubだけ急増でも黄
assert any("%E5%8A%A3%E5%8C%96" in u for u in x_queries)                # 日本語「劣化」も検索している
# 役割：Codexが劣化 → 司令塔はClaude Codeへの交代を提案。点検（Claude Code）は回復
assert roles["司令塔"]["verdict"] == "swap" and roles["司令塔"]["backup"] == "claude_code"
assert roles["調べもの"]["backup"] == "claude_code"        # Geminiは声が急増中なので平常のClaude Codeを先に選ぶ
assert any(m.startswith("🔁 司令塔・実装・調べもの・記録係・ブラウザ・見守り（Codex）：実測で劣化 → 一時的に Claude Code") for m in sent)
assert any("点検（Claude Code）：調子が戻った" in m for m in sent)

# 3回目：Codexの実測が回復、Geminiの声も平常に
S["marginlab"] = "<span>Nominal</span>"
S["spike"] = ""
S["xspike"] = ""
S["ghspike"] = ""
st = run()
print("\n".join(sent))
assert any("Codex：性能の実測が平常に戻った" in m for m in sent)
assert any("Gemini：『劣化した』系の書き込みがふだんの量に戻った" in m for m in sent)
assert any("Codex：Xの『劣化した』系の投稿がふだんの量に戻った" in m for m in sent)
assert any(m.startswith("✅ 司令塔・実装") and "調子が戻った" in m for m in sent)
page = (work / "docs" / "index.html").read_text(encoding="utf-8")
assert page.count('class="card fold"') == 3 and "役割ごとの担当AIと調子" in page
assert page.count('<div class="row">') == 3 and '<section class="now">' in page   # 一番上に3社の要約
assert page.index('class="now"') < page.index("AI地図") < page.index('class="card fold"')
assert "いつもどおり" in page or "公式に障害" in page
assert "（X・日本語含む）" in page
assert any("Gemini：GitHubの『劣化した』系の不具合報告がふだんの量に戻った" in m for m in sent)
assert "不具合報告（GitHub・openai/codex）" in page and "報告を見る" in page

# キーが無ければXには問い合わせない（お金がかからない）
del os.environ["X_BEARER_TOKEN"]
x_queries.clear()
st = run()
assert not x_queries and st["codex"]["x"] == {"enabled": False}

# 役割の見直し判定：点検を実装と同じAIにした場合、ブラウザを不向き寄りのAIにした場合
cfg2 = json.loads((work / "config.json").read_text(encoding="utf-8"))
by = {r["name"]: r for r in cfg2["roles"]}
by["点検"]["assigned"] = "codex"
by["ブラウザ"]["assigned"] = "gemini"
st2 = json.loads(json.dumps(st))
st2["gemini"]["overall"] = "green"        # Geminiも平常という前提で
r2 = {r["name"]: r for r in monitor.evaluate_roles(cfg2, st2)}
assert r2["点検"]["verdict"] == "review" and r2["点検"]["backup"] == "gemini"
assert r2["ブラウザ"]["verdict"] == "review" and r2["ブラウザ"]["backup"] == "codex"
print("OK: すべてのテストに合格（役割の判定も含む）")
