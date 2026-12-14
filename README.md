# 生成AIの波 見張り番（最小試作）

Claude Code / Codex / Gemini の「公式の障害」「性能の実測（任意）」「劣化した、という声の量（Hacker News、任意でX）」を30分おきに見て、
ダッシュボード（docs/index.html）を更新し、劣化・回復などの変化があったときだけスマホに通知します。
司令塔AIの役割（司令塔・実装・点検・調べもの・記録係・ブラウザ・見守り）ごとに、担当AIが今ふさわしいかと交代候補も出します。

- monitor.py … 本体（Python標準ライブラリのみ、インストール不要）
- aimap.py … 画面の一番上の「AI地図」（各AIの今のモデル、担当表、入れ替え案、Exbrainの片付け）
- config.json … 見張る対象、通知の基準、役割ごとの担当（roles の assigned を書き換えれば担当が変わる）
- .github/workflows/watch.yml … GitHubで30分おきに動かす設定
- tests/test_monitor.py, tests/test_aimap.py … ネット無しで動作確認するテスト

Xの声も数えるときは、GitHubの Secrets に X_BEARER_TOKEN を登録（X APIは有料・従量制。1日1回、3製品で1日3回だけ問い合わせる）。

手元で試す:  python monitor.py --dry-run
くわしい手順は Claude Doc「生成AIの波 見張り番：作り方の比較と試作」を参照。

## 30分おきに確実に動かす（外部タイマー）

GitHub の自動実行（schedule）は、動き始めたばかりのリポジトリだと半日に1回ほどに間引かれることがあります。
無料の外部タイマー（cron-job.org）から30分おきに「1回動かして」と GitHub に頼むと、確実に動きます。

1. GitHub で「この見張り番を動かすだけ」の鍵を作る
   Settings（右上の自分のアイコン）→ Developer settings → Personal access tokens → Fine-grained tokens → Generate new token
   - Repository access：Only select repositories → ai-wave-watch
   - Permissions：Actions を Read and write（ほかは触らない）
   - 有効期限：1年など。切れたら作り直して 3. の鍵を差し替える
2. cron-job.org で無料アカウントを作る
3. 「CREATE CRONJOB」で次のように登録する
   - URL：`https://api.github.com/repos/burariwalker/ai-wave-watch/actions/workflows/watch.yml/dispatches`
   - 実行間隔：Every 30 minutes
   - ADVANCED タブ
     - Request method：POST
     - Headers：`Authorization` = `Bearer （1.の鍵）`、`Accept` = `application/vnd.github+json`、`User-Agent` = `ai-wave-watch`
     - Request body：`{"ref":"main"}`
4. 「TEST RUN」で 204 が返れば成功。GitHub の Actions に「workflow_dispatch」の実行が並びます

鍵は cron-job.org と GitHub の中だけに置き、ほかの場所に貼らないでください。
重なって動いても、設定（concurrency）で1つずつ順番に動きます。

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
