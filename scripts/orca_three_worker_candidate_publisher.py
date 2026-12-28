"""Create immutable, task-scoped candidate commits from a validated three-worker plan."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


class CandidatePublicationError(RuntimeError):
    pass


def _git(args: list[str], cwd: Path, *, env=None) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True)
    if result.returncode:
        raise CandidatePublicationError("git_operation_failed:" + args[0])
    return result.stdout.decode("utf-8", errors="strict").strip()


def publish_candidate_commits(plan: dict, *, repo_root: str | Path) -> dict:
    if plan.get("status") != "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION":
        raise CandidatePublicationError("candidate_plan_status_invalid")
    if any(plan.get(flag) is not False for flag in ("execution_authorized", "patch_authorized", "merge_deploy_authorized")):
        raise CandidatePublicationError("candidate_plan_authority_escalation")
    source_run_id = plan.get("source_run_id")
    base_sha = plan.get("base_sha")
    if type(source_run_id) is not int or source_run_id <= 0 or not re.fullmatch(r"[0-9a-f]{40}", str(base_sha)):
        raise CandidatePublicationError("candidate_plan_identity_invalid")
    candidates = plan.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 3:
        raise CandidatePublicationError("exactly_three_candidates_required")
    repo = Path(repo_root).resolve()
    published = []
    for row in candidates:
        branch = row.get("candidate_branch")
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,99}", task_id):
            raise CandidatePublicationError("candidate_task_id_invalid")
        if branch != f"rea-candidate/{source_run_id}/{task_id}" or not re.fullmatch(
            r"rea-candidate/[1-9][0-9]{0,19}/[a-z0-9][a-z0-9._-]{2,99}", str(branch)
        ):
            raise CandidatePublicationError("candidate_branch_invalid")
        patch = base64.b64decode(row.get("patch_base64", ""), validate=True)
        if not patch or hashlib.sha256(patch).hexdigest() != row.get("patch_sha256"):
            raise CandidatePublicationError("candidate_patch_digest_mismatch")
        if row.get("base_sha") != base_sha:
            raise CandidatePublicationError("candidate_base_sha_mismatch")
        remote = _git(["ls-remote", "--heads", "origin", f"refs/heads/{branch}"], repo)
        if remote:
            raise CandidatePublicationError("candidate_branch_already_exists")
        scratch = Path(tempfile.mkdtemp(prefix="orca-candidate-"))
        worktree = scratch / "repo"
        patch_file = scratch / "worker.patch"
        try:
            _git(["fetch", "--no-tags", "origin", base_sha], repo)
            _git(["worktree", "add", "--detach", str(worktree), base_sha], repo)
            patch_file.write_bytes(patch)
            _git(["apply", "--index", "--binary", str(patch_file)], worktree)
            _git(["diff", "--cached", "--check"], worktree)
            changed = _git(["diff", "--cached", "--name-only"], worktree).splitlines()
            if sorted(changed) != sorted(row.get("changed_paths", [])):
                raise CandidatePublicationError("candidate_applied_paths_mismatch")
            env = os.environ.copy()
            env.update({"GIT_AUTHOR_NAME": "Orca REA Candidate", "GIT_AUTHOR_EMAIL": "orca-candidate@users.noreply.github.com",
                        "GIT_COMMITTER_NAME": "Orca REA Candidate", "GIT_COMMITTER_EMAIL": "orca-candidate@users.noreply.github.com"})
            _git(["commit", "-m", f"REA candidate {task_id} from run {source_run_id}"], worktree, env=env)
            candidate_sha = _git(["rev-parse", "HEAD"], worktree)
            if _git(["rev-parse", "HEAD^"], worktree) != base_sha:
                raise CandidatePublicationError("candidate_commit_parent_mismatch")
            push_env = os.environ.copy()
            token = push_env.get("GITHUB_TOKEN")
            if not token:
                raise CandidatePublicationError("candidate_publish_token_missing")
            # Supply credentials only to this git push process. Never persist a
            # token in the remote URL, repository config, or worker environment.
            push_env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "!f() { echo username=x-access-token; echo \"password=$GITHUB_TOKEN\"; }; f",
            })
            _git(["push", "origin", f"HEAD:refs/heads/{branch}"], worktree, env=push_env)
            remote = _git(["ls-remote", "--heads", "origin", f"refs/heads/{branch}"], repo)
            if not remote or remote.split()[0] != candidate_sha:
                raise CandidatePublicationError("candidate_remote_sha_mismatch")
            published.append({key: row[key] for key in (
                "task_id", "lease_id", "run_nonce", "worker_produced_sha", "patch_sha256", "base_sha", "candidate_branch"
            )} | {"candidate_sha": candidate_sha})
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo, capture_output=True)
            shutil.rmtree(scratch, ignore_errors=True)
    if len(published) != 3:
        raise CandidatePublicationError("partial_candidate_publication")
    return {"status": "THREE_CANDIDATES_PUBLISHED_PENDING_REA", "candidates": published,
            "execution_authorized": False, "patch_authorized": False, "merge_deploy_authorized": False}


def main() -> int:
    plan = json.loads(Path("/tmp/orca-three-worker-candidate-plan.json").read_text(encoding="utf-8"))
    result = publish_candidate_commits(plan, repo_root=".")
    Path("/tmp/orca-three-worker-published-candidates.json").write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    print("THREE_WORKER_CANDIDATES=" + result["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
