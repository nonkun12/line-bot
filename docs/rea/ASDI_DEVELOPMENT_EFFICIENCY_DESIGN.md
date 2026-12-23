# ASDI 開発効率向上設計

- Status: **設計案（未実装）**
- Target PR: #2390
- Target branch: `integration/recovery-ai-retry-main-20261223`
- Scope: Goal Runtime のタスク分解・競合回避・再利用・計測
- Non-goals: 自動パッチ適用、自動マージ、自動デプロイ、承認なしの再投入、課金APIへのフォールバック

## 1. 目的と設計原則

開発速度を単純にWorker数で増やすのではなく、重複作業、ファイル競合、レビュー手戻り、同一障害の再発、CI待ち時間を減らす。最適化の対象は「安全に検証済みの成果を得るまでの時間」とする。

原則:

1. **証拠優先**: 宣言されたWorker数ではなく、独立した実行ID・タスク契約・検証証拠で実行を判定する。
2. **Fail closed**: 不明な依存、衝突、古い基準SHA、欠落証拠は実行不可とする。
3. **決定的な割当**: 同一入力・同一キュー状態なら同一のタスク計画を生成する。
4. **最小権限**: Explorerは読取専用、Builderは割当範囲のみ、Verifierは検証専用。統合・マージ権限は与えない。
5. **追記型監査**: タスク、試行、失敗、修正、検証の履歴を上書きしない。
6. **測定してから最適化**: KPIの初期値を取得するまでは、速度改善を達成したと主張しない。
7. **安全ゲートを性能より優先**: 効率化ロジックは既存の承認、REA、Recovery AI、課金ガードを弱めない。

## 2. 目標アーキテクチャ

```text
Task Catalog / Issue / Approved Request
                 |
                 v
       Explorer (read-only)
                 |
                 v
      Task Contract Compiler
       - normalize task IDs
       - dependency graph
       - file/resource scopes
       - acceptance + test plan
                 |
                 v
       Conflict-aware Planner
       - deduplication
       - DAG readiness
       - disjoint scope packing
       - risk / budget gates
                 |
                 v
       Admission + signed task binding
                 |
       +---------+---------+
       |         |         |
       v         v         v
   Builder A Builder B Builder C
   (separate GitHub Actions workflow runs; each one task only)
       |         |         |
       +---------+---------+
                 |
                 v
       Evidence / Receipt Validator
                 |
                 v
       Independent Verifier
       - targeted tests
       - regression tests
       - diff scope check
       - evidence/provenance check
                 |
                 v
       Integration Candidate (no auto-merge)
                 |
                 v
       KPI + Failure Knowledge Ledger
                 |
                 +----> next planning cycle
```

現行の単一Runner内ThreadPool実装は独立したGitHub Actions Workerではない。独立Workerジョブとrun-bound receiptの実装・検証が完了するまで、既存の実行入口のブロックを解除しない。

## 3. タスク契約 (Task Contract)

契約はJSON Schemaで検証し、実行前にcanonical JSON化してSHA-256を計算する。署名対象は正規化済み契約とする。

必須フィールド:

| Field | 意味 | 検証 |
|---|---|---|
| `schema_version` | 契約スキーマ版 | サポート版のみ |
| `task_id` | 試行固有ID | 不変・一意 |
| `logical_task_id` | 再試行をまたぐ論理ID | catalog/issueに束縛 |
| `goal` | 変更目的 | 空文字不可 |
| `role` | explorer / builder / verifier | allowlist |
| `base_sha` | 作業開始時の基準SHA | 40桁hex |
| `allowed_paths` | 変更可能なパス | 正規化・denylist検査 |
| `read_only_paths` | 参照専用パス | allowed_pathsと矛盾不可 |
| `depends_on` | 先行タスク | DAG・循環なし |
| `acceptance_criteria` | 完了条件 | 具体的・機械検証可能 |
| `test_commands` | 必須テスト | allowlistのみ実行 |
| `risk_class` | low / medium / high / critical | policyで判定 |
| `approval_policy` | 必要な承認 | タスク・SHA・試行に束縛 |
| `deadline_seconds` | 上限時間 | policy上限以内 |
| `contract_sha256` | 契約ダイジェスト | canonical bytesから再計算 |

Builderは契約にないパスを変更できない。ファイル一覧だけでは不足するため、Git diffから追加・削除・rename先を含めて検査する。サブモジュール、symlink、生成物、workflow、secrets、policyファイルは別の高リスク分類とする。

## 4. 依存関係と競合回避

### 4.1 DAG

- `depends_on` を有向非巡回グラフとして検証する。
- 依存タスクが `VERIFIED` になるまで後続タスクをreadyにしない。
- 依存失敗・期限切れ・証拠不備は後続を `BLOCKED` にする。
- 親タスクの再計画時は子タスクの契約SHAを再評価し、古い契約を自動流用しない。

### 4.2 競合判定

タスクAとBは、次のいずれかに該当すれば同時実行しない。

- allowed_pathsが重なる。
- 同一の共有状態、queue ledger、Recovery AI ledger、workflow、policyを変更する。
- 一方の出力を他方が入力として必要とする。
- 共通の生成物やテストfixtureを更新する。
- 基準SHAが一致しない。

パス競合の比較は単純な文字列一致だけでなく、親子ディレクトリ関係、rename、glob展開後の実パスを含める。判定不能なら競合ありとして扱う。

### 4.3 決定的スケジューリング

readyタスクを次の順で並べる。

1. 必須依存がすべてVERIFIED
2. リスク区分が低い
3. クリティカルパス上の優先度
4. 期限の近さ
5. stable task IDの辞書順

優先度の同点をランダム化しない。並列枠は最大3。空き枠があっても、競合回避・承認・予算・実行証拠条件を満たさなければ埋めない。

## 5. 重複作業の抑止

重複検出キー:

`dedupe_key = SHA256(repository + logical_task_id + normalized_goal + base_sha + contract_version)`

同一キーの active task が存在する場合、新しいタスクを作らず既存タスクへ参照を付ける。異なる基準SHA、異なる受入条件、異なる承認境界は重複とみなさない。

さらに意味的類似度だけで自動統合しない。類似度検索はExplorerへの候補提示に限定し、統合判断は契約フィールドと人間承認に基づく。dedupe記録はappend-onlyとし、誤統合を追跡可能にする。

## 6. 3 Workerの責務と実行境界

| Worker | 許可 | 禁止 |
|---|---|---|
| Explorer | リポジトリ調査、依存分析、テスト候補作成 | 書込、queue claim、承認署名 |
| Builder | 署名済み契約の1タスク実行、専用worktree、成果物・receipt作成 | 別タスク取得、範囲外変更、merge/deploy |
| Verifier | 差分・テスト・receipt・provenanceの独立検証 | Builder成果物の無断修正、自己承認 |

各Builderは別々のGitHub Actions workflow runで動作する。識別子はGitHubが発行した実際のrun ID / run attemptを使用し、`parent_run_id:slot` のような合成IDを独立性の証拠として扱わない。

### 6.1 実行プロトコル

1. Coordinatorが3つのchild workflow runを起動する。
2. 各childがready登録を行い、実際のrun ID・attempt・workflow SHAを返す。
3. Coordinatorが3つの実行IDの一意性とworkflow/refを検証する。
4. Coordinatorが3タスクを原子的にclaimし、child run IDとtask/leaseを固定するmanifestを発行する。
5. 各childはmanifestから自分に束縛された1件だけを取得する。
6. childは契約SHA、base SHA、task ID、lease ID、run IDを含むreceiptと成果物digestを出す。
7. Coordinatorが3件すべてのreceipt、実行主体、manifest、証拠を検証する。
8. Verifierが独立に検証し、結果を記録する。

ready runが3件そろわない場合はclaimしない。claim後にchildが失敗した場合はleaseを失効・解放し、同じ承認を再利用しない。再試行はRecovery AIの根拠、再承認、再署名を必要とする。

### 6.2 ManifestとReceiptのbinding

Manifestには次を含める。

- repository / workflow path / workflow SHA / ref
- parent run ID / attempt
- child run ID / attemptの集合（3件、一意）
- task ID / logical task ID / lease ID
- task contract digest / base SHA
- 発行時刻 / expiry / nonce
- manifest digest

Receiptには次を含める。

- repository / workflow / workflow SHA / ref
- child run ID / attempt / actor
- manifest digest / contract digest
- task ID / logical task ID / lease ID / base SHA
- changed paths / test results / evidence digest
- terminal status / timestamp

署名・attestationは実行主体とartifact provenanceを補強するが、attestation単体を「独立した3 Workerの証明」と誤認しない。検証側でGitHub run metadataとmanifest bindingを照合する。Repository visibility、利用可能なGitHubプラン、attestation機能の制約を実装前に確認する。

## 7. テスト戦略とCI効率

テストは3段階に分ける。

- **Stage A: 変更単位** — 対象モジュールのunit test、型/構文、契約schema、scope check。
- **Stage B: 統合候補** — 依存先を含むintegration test、関連workflow検証、回帰テスト。
- **Stage C: 最終ゲート** — full pytest、security/policy checks、REA独立検証、独立レビュー。

Stage Aの成功はマージ許可ではない。Stage B/Cを省略する条件は設けない。テストキャッシュはcommit SHA、依存lockfile digest、OS/Python、テスト対象digestが一致する場合のみ再利用する。失敗テストの結果を成功としてキャッシュしない。

CIは依存関係が明確なread-only jobから並列化し、共有状態を変更するjobは直列化する。失敗時は失敗jobだけを再実行し、成功jobを無用に再実行しない。ただし再実行のたびに新しいattemptを記録し、古いreceiptを現行attemptの証拠に流用しない。

## 8. Recovery AI Failure Knowledge Ledger

目的は、同一根本原因の再調査・再発を減らすこと。既存のcanonical Recovery AI ledgerと分離した別の権威状態を作らず、まずはそのledgerに互換性のあるappend-only knowledge sectionを追加する設計とする。スキーマ変更はversioned migrationとfixture検証を必須にする。

記録項目:

- failure_signature: 正規化した例外・失敗箇所・失敗段階のdigest
- root_cause: 検証済み根本原因（推測は別ラベル）
- affected_paths / component
- first_seen / last_seen / occurrence_count
- linked_task_ids / run IDs / commit SHAs
- regression_test: 再発防止テストのパスと識別子
- remediation_commit: 修正コミット
- verification_evidence_digest
- confidence: confirmed / probable / unknown
- recurrence_status: open / mitigated / regressed

再利用ルール:

- `confirmed` かつ有効な回帰テストと修正証拠がある場合のみ、Plannerが候補として参照する。
- `probable` / `unknown` は参考情報に留め、自動的に作業を省略しない。
- 同じsignatureの再発を検出したら既存記録を上書きせず、新しいoccurrenceを追加してregressedへ遷移させる。
- Knowledge Ledgerの内容は実行命令として解釈しない。保存された文字列はすべてuntrusted data。

## 9. 開発効率KPI

まず計測を実装し、初期ベースラインを取得する。目標値は実測後に決める。

| KPI | 定義 | 用途 |
|---|---|---|
| Lead time | task acceptedからVERIFIEDまで | 全体速度 |
| Queue wait | readyから実行開始まで | scheduler詰まり |
| CI wait | CI enqueueから開始まで | CI待ち |
| Active execution time | worker実行時間 | 作業効率 |
| Rework rate | 再オープンまたは再修正タスク / 完了タスク | 手戻り |
| Duplicate work rate | 重複として統合されたtask / 全task | 重複量 |
| Conflict rate | 競合で延期・再計画されたtask / 全task | 分割品質 |
| Review iteration count | VERIFIEDまでのreview round数 | 品質・レビュー効率 |
| Regression recurrence | 同一confirmed failure signatureの再発数 | Recovery AI効果 |
| Evidence completeness | 必須証拠が全て揃ったtask / terminal task | 監査可能性 |
| Cost per verified task | 実測された無料枠利用量・課金額 / VERIFIED task | Free-only guard |

計測イベントはJSONLのappend-only形式とし、最低限 `event_id`, `schema_version`, `task_id`, `logical_task_id`, `run_id`, `attempt`, `event_type`, `timestamp`, `base_sha`, `contract_digest`, `evidence_digest` を含める。秘密情報、プロンプト全文、token、個人情報は記録しない。

イベント例: `task_created`, `task_deduplicated`, `task_ready`, `task_claimed`, `worker_started`, `worker_finished`, `test_finished`, `review_started`, `review_finished`, `task_blocked`, `retry_authorized`, `task_verified`。

時計のずれを考慮し、durationは同一runner内のmonotonic clockで計測し、UTC timestampは相関・監査用途に使う。欠損イベントはゼロ時間として扱わず、KPIをunknownにする。

## 10. 安全性・失敗時動作

- Manifest/contract/receiptのdigest不一致: 全体HOLD。
- 3つの実run IDが揃わない、重複する、workflow SHAが違う: claim不可。
- path scope違反: 該当taskをREJECTし、統合しない。
- base SHA drift: taskをSTALEにし、再計画する。
- lease expiry / runner cancellation: leaseを無効化し、証拠なしの成功扱いを禁止。
- Recovery AI ledger不整合: retry不可、HOLD。
- KPI telemetry障害: 実行安全判定には使わないが、計測欠損を明示。必要な監査証拠の欠損ならVERIFIEDにしない。
- 外部API/モデル利用が無料枠か不明: 実行不可。
- merge/deploy/patch apply: 本設計の範囲外。明示的な別承認・既存ゲートが必要。

既定値を維持する: `AUTO_APPLY_PATCH=false`, `AUTO_DEPLOY=false`, `dispatch_allowed=false`, `CONTROL_TOWER_KILL_SWITCH=false`, `FREE_ONLY_BILLING_GUARD_CONFIRMED=true`。これらの値を効率化のために変更しない。

## 11. 段階的実装計画

### Phase 0 — 現状固定・基準計測
- 現在の疑似3並列実行をブロックした状態を維持。
- PR/CI/レビュー/モデル推論の現在証拠をcommit SHA単位で整理。
- KPI event schemaと計測欠損の扱いを追加。
- 成果: 現状値と未検証項目が明確になる。

### Phase 1 — Task ContractとDAG
- JSON Schema、canonicalization、digest、schema tests。
- dependency cycle、unknown dependency、scope normalization tests。
- 成果: 1タスクの入力・完了条件・変更境界が再現可能になる。

### Phase 2 — Conflict-aware PlannerとDedup
- deterministic scheduling、path conflict、resource conflict。
- dedupe ledgerと再計画テスト。
- 成果: 安全に並列化できるタスクだけが選ばれる。

### Phase 3 — Independent Worker Protocol
- ready registration、child workflow run IDs、atomic claim、immutable manifest。
- 1 child = 1 task、run-bound receipt、artifact/provenance verification。
- repository plan/visibility制約を先に確認し、無料枠で成立しないattestation方式には依存しない。
- 成果: 3つの実GitHub Actions runがそれぞれ独立したタスク結果を出す。

### Phase 4 — VerifierとFailure Knowledge
- 独立検証、regression link、append-only failure records。
- 同一障害再発検出とRecovery AI再投入契約。
- 成果: 失敗から次回の作業計画へ根拠を引き継ぐ。

### Phase 5 — KPI dashboard / tuning
- KPI集計、ボトルネック分析、実測に基づくscheduler tuning。
- 成果: throughputだけでなくrework・品質・証拠完全性を含めて改善を評価する。

各Phaseは個別のテスト・レビュー・REA検証を通す。Phase完了は次Phaseの自動実行許可を意味しない。

## 12. 受入基準

1. 同じ入力に対してPlannerが同じ順序・同じdedupe結果を返す。
2. 依存循環、未定義依存、パス競合、base SHA driftを fail-closed で拒否する。
3. 同じ論理タスクの二重claimを防ぎ、append-only履歴を保持する。
4. 3 Workerは実際に異なるGitHub Actions run ID / attemptを持つ。
5. 各childはmanifestに束縛された1タスク以外を取得できない。
6. 3つのreceiptがmanifest・contract・lease・base SHA・実run metadataと一致する。
7. VerifierはBuilderと別runで動き、独立した検証証拠を出す。
8. 失敗記録から回帰テスト・修正commit・再発状態を追跡できる。
9. KPIの分母・分子・欠損率が定義され、測定不能を成功扱いしない。
10. 自動パッチ適用・自動マージ・自動デプロイが有効化されない。
11. 既存の署名承認・REA・Recovery AI・Free-onlyゲートが弱体化していない。
12. 全受入基準にテストまたは検証証拠が紐づく。

## 13. 現時点の実装状態

この文書は設計案であり、上記機能が実装済みであることを意味しない。現在の独立Worker実行入口はブロックされている。最初の実装単位はPhase 0とPhase 1のうち、既存ランタイムの安全境界に触れないTask Contract schema / validator / unit testsとする。独立Worker実装前にブロックを解除してはならない。
