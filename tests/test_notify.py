"""通知（GitHubのお知らせ＝メール）のテスト。ネットにはつながない。  python -I tests/test_notify.py"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor  # noqa: E402

sent = []
monitor._send = lambda req: sent.append(req) or True   # 本当には送らず、送る中身だけ記録する

for k in ("NTFY_TOPIC", "DISCORD_WEBHOOK_URL", "LINE_CHANNEL_TOKEN", "LINE_USER_ID"):
    os.environ.pop(k, None)
os.environ.update({"GITHUB_REPOSITORY": "someone/ai-wave-watch", "GITHUB_TOKEN": "dummy"})

monitor.notify([])                                   # 変化がなければ何も送らない
assert sent == []
monitor.notify(["🔴 Exbrain：毎晩の片付けが失敗した", "🆕 Claude：Opus 5.6 に変わった"])
assert len(sent) == 1
req = sent[0]
assert req.full_url == "https://api.github.com/repos/someone/ai-wave-watch/issues"
body = json.loads(req.data)
assert "（2件）" in body["title"] and "Opus 5.6" in body["body"]
assert "https://someone.github.io/ai-wave-watch/docs/" in body["body"]
assert req.get_header("Authorization") == "Bearer dummy"
assert body["assignees"] == ["someone"]
assert body["body"].startswith("@someone ")   # 持ち主へのメンションでも通知させる
print("OK: 変化があった日だけ、GitHubのお知らせを1件書く")
