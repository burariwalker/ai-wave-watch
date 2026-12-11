# 生成AIの波 見張り番（最小試作）

Claude Code / Codex / Gemini の「公式の障害」「性能の実測（任意）」「劣化した、という声の量（Hacker News、任意でX）」を30分おきに見て、
ダッシュボード（docs/index.html）を更新し、劣化・回復などの変化があったときだけスマホに通知します。
司令塔AIの役割（司令塔・実装・点検・調べもの・記録係・ブラウザ・見守り）ごとに、担当AIが今ふさわしいかと交代候補も出します。

- monitor.py … 本体（Python標準ライブラリのみ、インストール不要）
- config.json … 見張る対象、通知の基準、役割ごとの担当（roles の assigned を書き換えれば担当が変わる）
- .github/workflows/watch.yml … GitHubで30分おきに動かす設定
- tests/test_monitor.py … ネット無しで動作確認するテスト

Xの声も数えるときは、GitHubの Secrets に X_BEARER_TOKEN を登録（X APIは有料・従量制。1日1回、3製品で1日3回だけ問い合わせる）。

手元で試す:  python monitor.py --dry-run
くわしい手順は Claude Doc「生成AIの波 見張り番：作り方の比較と試作」を参照。
