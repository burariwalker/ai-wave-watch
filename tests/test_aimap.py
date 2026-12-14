"""AI地図（aimap.py）のテスト。ネットにつながずに動く。  python -I tests/test_aimap.py  で実行"""
import base64
import html
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aimap  # noqa: E402

now = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)
cfg = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))

# ---------- 1. モデル名の読み取り（各社ページの書き方をまねた作り物） ----------
claude_page = """| Claude API ID | `claude-fable-5-2` | `claude-opus-5-5` | `claude-sonnet-5-5` | `claude-haiku-5-5` |
| [Claude Opus 4.5] ... `claude-opus-4-5-20251101` ... `claude-sonnet-4-6` `claude-mythos-5-2`"""
assert [m["name"] for m in aimap.parse_claude(claude_page)] == ["Fable 5.2", "Opus 5.5", "Sonnet 5.5", "Haiku 5.5"]

codex_page = """2026-12-12 Codex CLI 0.177.4 ... GPT-6.3 Astra is now the default model in the bundled catalog.
Added GPT-6.2 Sol and Astra to model catalogs, with Sol as the default. Retiring GPT-5.6 Sol and Terra:
GPT-5.6 Sol → GPT-6.2 Sol, GPT-5.6 Terra → GPT-6.1 Terra. The GPT-6 The"""
cx = aimap.parse_codex(codex_page)
assert cx[0] == {"family": "default", "name": "GPT-6.3 Astra", "label": "Codexの標準"}, cx
assert [m["name"] for m in cx[1:]] == ["GPT-6.2 Sol", "GPT-6.1 Terra"], cx   # 標準と同じ Astra は2回出さない

gemini_page = """`gemini-4-argon` `gemini-3.8-flash` `gemini-3.8-live` `gemini-3.8-flash-tts` `gemini-3.5-flash-lite`
`gemini-3.1-pro-preview` `gemini-2.5-pro` <a href="#gemini-25-flash"> /models/gemini-25-pro `gemini-embedding-2` `gemini-3.1-flash-image`"""
assert [m["name"] for m in aimap.parse_gemini(gemini_page)] == \
    ["Gemini 4 Argon", "Gemini 3.8 Flash", "Gemini 3.5 Flash-Lite"]

pages = {"claude": claude_page, "codex": codex_page, "gemini": gemini_page}
def fetch(url):
    for k, v in pages.items():
        if k in url or (k == "codex" and "chatgpt" in url) or (k == "gemini" and "google" in url):
            return v
    return None

m1, ev1 = aimap.check_models(cfg["aimap"], fetch, {}, "2026-12-14")
assert not ev1 and m1["claude"]["models"][1]["since"] == "2026-12-14" and m1["claude"]["models"][1]["first"]
pages["claude"] = claude_page.replace("claude-opus-5-5", "claude-opus-5-6")
m2, ev2 = aimap.check_models(cfg["aimap"], fetch, m1, "2026-12-20")
assert ev2 == ["🆕 Claude：Opus 5.6 に変わった（前は Opus 5.5）"], ev2
opus = [m for m in m2["claude"]["models"] if m["family"] == "opus"][0]
assert opus["since"] == "2026-12-20" and not opus["first"]
fable = [m for m in m2["claude"]["models"] if m["family"] == "fable"][0]
assert fable["since"] == "2026-12-14"                    # 変わっていない系統は前の日付のまま
pages["gemini"] = None                                     # 取れなかったら前回の値を残す
m3, _ = aimap.check_models(cfg["aimap"], fetch, m2, "2026-12-21")
assert not m3["gemini"]["ok"] and m3["gemini"]["models"] == m2["gemini"]["models"]

# ---------- 2〜4. Exbrain（作り物の非公開リポジトリ） ----------
SECRET = "日記の中身（画面に出てはいけない）"
TABLE = f"""# 担当表
{SECRET}
| 役 | 担当AI |
|---|---|
| 司令塔 | claude_code |
| 実装 | codex |
| 点検 | claude_code |
| 調べもの | gemini |
| 記録係 | codex |
| ブラウザ | codex |
| 見守り | gemini |

見張り番：C:/Users/someone/code/ai-wave-watch
"""
WAITING = f"""- [ ] 担当入れ替え 1214-0300-codex：実装→Claude Code（{SECRET}）
- [x] 担当入れ替え 1201-0300-gemini：済み
- [ ] 別の承認：{SECRET}
"""
files = {}
runs = {}


def b64(s):
    return {"content": base64.b64encode(s.encode("utf-8")).decode()}


def fake_gh(path, token):
    assert token == "dummy-read-token"
    if "/contents/" in path:
        name = Path(path.split("/contents/")[1].split("?")[0]).name
        from urllib.parse import unquote
        name = unquote(name)
        return b64(files[name]) if name in files else None
    if path.endswith("runs?per_page=5"):
        return {"workflow_runs": runs["list"]}
    if "/jobs" in path:
        return {"jobs": [{"steps": [{"name": "片付け", "conclusion": runs["tidy"]}]}]}
    if "/commits" in path:
        return [{"commit": {"committer": {"date": "2026-12-14T03:00:00Z"}}}]
    raise AssertionError(path)


aimap._gh = fake_gh
files.update({"担当表.md": TABLE, "動かす場所.txt": "クラウド\n", "承認待ち.md": WAITING})
runs.update({"list": [{"id": 1, "status": "completed", "conclusion": "success",
                       "updated_at": "2026-12-13T13:31:00Z"}], "tidy": "success"})

ex = aimap.check_exbrain(cfg, cfg["roles"], now, token="dummy-read-token")
assert ex["table"]["ok"] and not ex["table"]["problems"] and ex["table"]["roles"]["司令塔"] == "claude_code"
assert ex["mode"] == "cloud" and ex["proposals"] == 1
assert aimap.exbrain_light(ex, now) == ("green", "片付けは成功")

# 見張り番の担当がずれていたら、担当表にそろえる
cfg2 = json.loads(json.dumps(cfg))
for r in cfg2["roles"]:
    if r["name"] == "司令塔":
        r["assigned"] = "codex"
assert aimap.align_roles(cfg2, ex) == ["司令塔：codex→claude_code"]
assert next(r for r in cfg2["roles"] if r["name"] == "司令塔")["assigned"] == "claude_code"

# 公開される画面と data.json に、Exbrain の中身が入らないこと
cur = {k: {"overall": "green"} for k in aimap.AI_KEYS}
roles = [{"name": r["name"], "assigned": r["assigned"], "verdict": "ok"} for r in cfg2["roles"]]
am = aimap.build(cfg2, cur, roles, ex, m1, ["司令塔：codex→claude_code"], now)
page, data = aimap.render(am, html.escape), json.dumps(am, ensure_ascii=False)
for out in (page, data):
    assert SECRET not in out and "C:/Users" not in out and "1214-0300" not in out
assert "承認待ちの入れ替え案 1件" in page and "見張り番の担当をそろえた" in page
assert "司令塔・点検" in page and "Opus 5.5" in page and "記録開始" in page

# 片付けが失敗したら赤、戻ったら緑で、そのときだけ通知
runs.update({"list": [{"id": 2, "status": "completed", "conclusion": "failure",
                       "updated_at": "2026-12-14T13:31:00Z"}] + runs["list"]})
ex_bad = aimap.check_exbrain(cfg, cfg["roles"], now, token="dummy-read-token")
am_bad = aimap.build(cfg, cur, roles, ex_bad, m1, [], now)
assert am_bad["exbrain"]["light"] == "red"
assert aimap.diff_exbrain(am["exbrain"], am_bad["exbrain"]) == ["🔴 Exbrain：毎晩の片付けが失敗した"]
assert aimap.diff_exbrain(am_bad["exbrain"], am["exbrain"]) == ["🟢 Exbrain：毎晩の片付けが戻った"]
assert aimap.diff_exbrain(am["exbrain"], am["exbrain"]) == []

# クラウドで片付ける設定なのに、36時間以上成功が無ければ赤
runs.update({"list": [{"id": 3, "status": "completed", "conclusion": "success",
                       "updated_at": "2026-12-12T13:31:00Z"}], "tidy": "success"})
ex_old = aimap.check_exbrain(cfg, cfg["roles"], now, token="dummy-read-token")
assert aimap.exbrain_light(ex_old, now)[0] == "red"

# 担当表の書き方がおかしい（点検＝実装、知らないAI名）なら赤にして、見張り番の担当は変えない
files["担当表.md"] = TABLE.replace("| 実装 | codex |", "| 実装 | claude_code |").replace("| 見守り | gemini |", "| 見守り | gpt |")
ex_badtable = aimap.check_exbrain(cfg, cfg["roles"], now, token="dummy-read-token")
light, why = aimap.table_light(ex_badtable)
assert light == "red" and "点検と実装が同じAI" in why and "gpt" in why, why
assert aimap.align_roles(json.loads(json.dumps(cfg)), ex_badtable) == []

# 鍵が無ければ Exbrain には触らない（灰色の「未接続」）
assert aimap.check_exbrain(cfg, cfg["roles"], now, token="") == {"connected": False}
assert aimap.table_light({"connected": False})[0] == "gray"

print("OK: AI地図のテストに合格（モデル名・担当表・片付け・中身を出さないこと）")
