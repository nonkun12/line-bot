# 星を拾った夜 — Cloud hourly production v1

- 毎時1回、GitHub ActionsのUbuntu runnerだけで候補バンドルを作成する。
- Mac/Bonsai/Hermesは不要。Macは将来の助言・レビュー専用。
- 有料API、外部素材ダウンロード、公開、正史の上書きは行わない。
- 生成物：構造化シナリオ、脚本、絵コンテ、ショットリスト、音楽設計、ゲーム分岐案、構造Critic、オリジナルMIDI/WAV、SHA-256 manifest。
- 各時間のfocus taskは6テーマで順番に変わる。候補はcriticと人間の確認が必要。
- `--render-animatic` 指定時は、5カットのイラスト調アニマティックMP4とオリジナル仮音源を生成する。これは完成版のキャラクターアニメーションではなく、構図・尺・音楽同期を確認するプレビュー。
- ArtifactはGitHub Actionsに14日保存。workflow_dispatchで手動実行も可能。

## 起動方法
このworkflowがdefault branchへ取り込まれた後、ActionsのRun workflowから手動実行できる。最初は1回だけ実行し、artifact内のMP4・MIDI/WAV・manifestを確認する。workflow_callによる上位workflowからの呼び出しも維持する。
