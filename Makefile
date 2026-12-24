SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

PYTHON ?= python3
BASE_REF ?= HEAD~1
RUN_ID ?= local-$(shell date -u +%Y%m%d-%H%M%S)
AS_OF ?=
MAX_TTL_DAYS ?= 30
WARN_DAYS ?= 5
# Fail-closed default: CLOSE_CANDIDATE requires an explicit override.
ALLOW_ACTIONS ?= CREATE,COMMENT
REPO ?=
TOKEN_ENV ?= GITHUB_TOKEN

L1_ENV := TZ=UTC LC_ALL=C.UTF-8 LANG=C.UTF-8 PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1
STATE_DIR := .loop_state
ART_DIR := .loop_artifacts

.PHONY: help l1-drift l1-pregate l1-main l1-quarantine-observe l1-random \
        test-quarantine-pipeline ttl-check ttl-format ttl-plan-dryrun ttl-dryrun \
        gate-l1-bundle clean-artifacts

help: ## 利用可能なターゲットを表示
	@grep -E '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F '## ' '{printf "  %-26s %s\n", $$1, $$2}'

l1-drift: ## 未追跡ファイル・環境ドリフトを検知
	@mkdir -p $(STATE_DIR) $(ART_DIR)
	$(L1_ENV) $(PYTHON) scripts/check_l1_drift.py

l1-pregate: ## L1事前検証（差分・改変検知・Main Gate・証跡出力）
	@mkdir -p $(STATE_DIR) $(ART_DIR)
	$(L1_ENV) $(PYTHON) scripts/pregate_local.py \
		--base-ref "$(BASE_REF)" \
		--run-id "$(RUN_ID)" \
		--state-file "$(STATE_DIR)/l1_state.json" \
		--attestation-file "$(STATE_DIR)/l1_attestation.json"

l1-main: ## 隔離テスト除外の決定論Main Gate（合否判定用）
	@mkdir -p $(ART_DIR)
	$(L1_ENV) $(PYTHON) -m pytest -q -m "not quarantine" -o cache_dir=/tmp/pytest_l1_cache \
		2>&1 | tee $(ART_DIR)/main_pytest.log

l1-quarantine-observe: ## 隔離テストの観測実行（合否には不介入）
	@mkdir -p $(ART_DIR)/quarantine
	-$(L1_ENV) $(PYTHON) -m pytest -q -m "quarantine" \
		--junitxml=$(ART_DIR)/quarantine/junit.xml \
		> $(ART_DIR)/quarantine/pytest.log 2>&1

l1-random: ## 順序依存・反復リークの昇格前チェック（複数シード）
	$(L1_ENV) $(PYTHON) -m pytest -q -m "not quarantine" --randomly-seed=101 --count=3
	$(L1_ENV) $(PYTHON) -m pytest -q -m "not quarantine" --randomly-seed=202 --count=3

test-quarantine-pipeline: ## quarantineパイプラインの回帰テスト（単体）
	@mkdir -p $(ART_DIR)/unit
	$(L1_ENV) $(PYTHON) -m pytest -q tests/test_quarantine_pipeline.py \
		--junitxml=$(ART_DIR)/unit/junit.xml \
		2>&1 | tee $(ART_DIR)/unit/pytest.log

ttl-check: ## quarantineマーカーのTTL・Issue紐付けをAST検証（非strictでレポート生成）
	@mkdir -p $(ART_DIR)/ttl
	@ARGS=(--tests-dir tests --max-ttl-days "$(MAX_TTL_DAYS)" --warn-days "$(WARN_DAYS)" --out "$(ART_DIR)/ttl/quarantine_report.json"); \
	if [ -n "$(AS_OF)" ]; then ARGS+=(--as-of "$(AS_OF)"); fi; \
	$(L1_ENV) $(PYTHON) scripts/check_quarantine_ttl.py "${ARGS[@]}"

ttl-format: ttl-check ## レポートからMarkdown/Webhookペイロードを整形
	$(L1_ENV) $(PYTHON) scripts/format_quarantine_report.py \
		--report "$(ART_DIR)/ttl/quarantine_report.json" \
		--md-out "$(ART_DIR)/ttl/quarantine_summary.md" \
		--payload-out "$(ART_DIR)/ttl/quarantine_webhook.json"

ttl-plan-dryrun: ttl-check ## Issue同期計画をドライラン生成（API送信なし）
	@ARGS=(--report "$(ART_DIR)/ttl/quarantine_report.json" \
		--allow-actions "$(ALLOW_ACTIONS)" \
		--close-resolved \
		--plan-out "$(ART_DIR)/ttl/quarantine_issue_plan.json"); \
	if [ -n "$(REPO)" ]; then ARGS+=(--repo "$(REPO)" --token-env "$(TOKEN_ENV)"); fi; \
	$(L1_ENV) $(PYTHON) scripts/sync_quarantine_issues.py "${ARGS[@]}"

ttl-dryrun: ttl-format ttl-plan-dryrun ## TTL検証・整形・同期計画ドライランを一括実行

gate-l1-bundle: l1-pregate test-quarantine-pipeline ttl-dryrun ## L1事前検証＋回帰テスト＋TTLドライランを一括実行

clean-artifacts: ## ローカルの一時成果物を削除（.loop_state は保持）
	rm -rf $(ART_DIR) /tmp/pytest_l1_cache /tmp/pytest_l1_quarantine.xml /tmp/pytest_l1_stability_cache
