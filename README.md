# 生成AIの波 見張り番（最小試作）

Claude Code / Codex / Gemini の「公式の障害」「性能の実測（任意）」「劣化した、という声の量（Hacker News・GitHubの不具合報告、任意でX）」を毎朝1回見て、
ダッシュボード（docs/index.html）を更新し、劣化・回復などの変化があった日だけメールで知らせます。
司令塔AIの役割（司令塔・実装・点検・調べもの・記録係・ブラウザ・見守り）ごとに、担当AIが今ふさわしいかと交代候補も出します。

- monitor.py … 本体（Python標準ライブラリのみ、インストール不要）
- aimap.py … 画面の一番上の「AI地図」（各AIの今のモデル、担当表、入れ替え案、Exbrainの片付け）
- config.json … 見張る対象、通知の基準、役割ごとの担当（roles の assigned を書き換えれば担当が変わる）
- .github/workflows/watch.yml … GitHubで毎朝1回動かす設定
- tests/ … ネット無しで動作確認するテスト

GitHubの不具合報告は、各製品の公開リポジトリ（anthropics/claude-code・openai/codex・google-gemini/gemini-cli）で、題名に「degraded / worse / quality」などがある報告の数を数えます（鍵の登録は不要）。言葉は config.json の gh_issues で変えられます。

Xの声も数えるときは、GitHubの Secrets に X_BEARER_TOKEN を登録（X APIは有料・従量制。1日1回、3製品で1日3回だけ問い合わせる）。

手元で試す:  python monitor.py --dry-run
くわしい手順は Claude Doc「生成AIの波 見張り番：作り方の比較と試作」を参照。

## 動く回数と通知

- 毎朝7時（日本時間）に1回動きます。GitHub側の混雑で数時間遅れることがあります。急ぎで見たいときは Actions の「Run workflow」で手動実行できます
- 変化があった日だけ、このリポジトリに「お知らせ」（Issue）を1件書きます。GitHubが持ち主の登録メールアドレスにメールを送るので、鍵の登録はいりません
- お知らせはダッシュボードと同じく誰でも見られます。中身はAIの調子とExbrainの状態（色）だけです
- メールが来ないときは、GitHub の Settings → Notifications で「Email」が有効か、このリポジトリを Watch しているかを見てください
- ntfy・Discord・LINE にも送りたいときは、使うものだけ Secrets に登録すれば一緒に届きます

## AI地図（画面の一番上）

各AIの「今のモデル名と変わった日」「担当している役」「調子」、担当表・入れ替え案・Exbrainの毎晩の片付けを1枚にまとめます。

- モデル名：各社の公式ページ（config.json の aimap.models）を6時間に1回読むだけ。鍵もお金もいりません。変わったら通知します
- 担当表：Exbrain の 99_System/担当表.md を読み、見張り番の担当（config.json の roles の assigned）がずれていたら担当表にそろえます。担当表そのものは書き換えません
- 赤になるとき：担当表が読めない・書き方がおかしい（点検と実装が同じAIなど）、毎晩の片付けが失敗した、クラウドで片付ける設定なのに36時間以上成功していない
- 画面に出すのは状態（色・件数・日時）だけ。日記や承認待ちの中身、担当表の本文は出しません

Exbrain（非公開）を読むには、読むだけの鍵を1つ登録します。登録しなければ、その欄は灰色の「未接続」になるだけです。

1. GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token
   - Repository access：Only select repositories → exbrain-memory
   - Permissions：Contents を Read-only、Actions を Read-only（ほかは触らない）
2. ai-wave-watch → Settings → Secrets and variables → Actions → New repository secret
   - Name：`EXBRAIN_READ_TOKEN`、Secret：1.の鍵
