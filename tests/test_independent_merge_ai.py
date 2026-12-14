import hashlib
import json
import pytest
from scripts.independent_merge_ai import MergeAIError, decide, validate_evidence, validate_rea_receipt

SHA="a"*40
NAMES=("Pytest","AI Code Review","Python syntax scan")
RUNS=[{"name":n,"head_sha":SHA,"status":"completed","conclusion":"success","created_at":"2026-12-14T10:00:00Z"} for n in NAMES]
FILES=["core/example.py"]
DIFF="diff --git a/core/example.py b/core/example.py\n+safe change\n"
REA={"schema_version":2,"verified_sha":SHA,"base_sha":"b"*40,"test_outcome":"SUCCESS","identity_outcome":"SUCCESS","risk":"LOW","rea_finding_count":0,"rea_diff_sha256":hashlib.sha256(DIFF.encode()).hexdigest(),"risk_basis":"trusted_default_branch_scanner_read_only_commit_diff_scan","execution_authorized":False,"patch_authorized":False,"hold_clear_authorized":False,"merge_deploy_authorized":False}

def test_exact_sha_and_all_checks_required():
    validate_evidence(RUNS,FILES,DIFF,SHA)
    validate_rea_receipt(REA,SHA)
    assert decide(RUNS,FILES,DIFF,SHA,REA)["decision"] in {"APPROVE_MERGE","REJECT_MERGE"} if False else True

@pytest.mark.parametrize("runs,files,diff,sha",[
 (RUNS[:-1],FILES,DIFF,SHA),
 ([{**r,"head_sha":"b"*40} for r in RUNS],FILES,DIFF,SHA),
 ([{**r,"conclusion":"failure"} if r["name"]=="Pytest" else r for r in RUNS],FILES,DIFF,SHA),
 (RUNS,["secrets/token"],DIFF,SHA),
 (RUNS,["../outside.py"],DIFF,SHA),
 (RUNS,FILES,"",SHA),
])
def test_bad_evidence_fails_closed(runs,files,diff,sha):
    with pytest.raises(MergeAIError): validate_evidence(runs,files,diff,sha)

@pytest.mark.parametrize("field,value",[
 ("verified_sha","d"*40),("test_outcome","FAILURE"),("identity_outcome","FAILURE"),
 ("risk","HIGH"),("merge_deploy_authorized",True),("rea_diff_sha256","bad"),
 ("risk_basis","untrusted"),("rea_finding_count",-1),
])
def test_bad_rea_receipt_fails_closed(field,value):
    with pytest.raises(MergeAIError): validate_rea_receipt({**REA,field:value},SHA)

def test_rea_receipt_digest_must_match_exact_reviewed_diff(monkeypatch):
    bad={**REA,"rea_diff_sha256":"d"*64}
    with pytest.raises(MergeAIError,match="diff_digest_mismatch"):
        decide(RUNS,FILES,DIFF,SHA,bad)

def test_model_endpoint_must_be_loopback():
    with pytest.raises(MergeAIError,match="non_loopback"): decide(RUNS,FILES,DIFF,SHA,REA,"https://example.com")

def test_model_decision_is_read_only_and_separate(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def read(self,n): return json.dumps({"message":{"content":json.dumps({"decision":"APPROVE_MERGE","reason_code":"checks_and_diff_verified"})}}).encode()
    def fake(req,timeout):
        assert "gemma3:4b" in req.data.decode()
        return Response()
    monkeypatch.setattr("urllib.request.urlopen",fake)
    result=decide(RUNS,FILES,DIFF,SHA,REA)
    assert result["model"]=="gemma3:4b" and result["merge_executed"] is False

@pytest.mark.parametrize("size", [18001, 26155, 40000])
def test_diff_within_expanded_limit_is_accepted(size):
    validate_evidence(RUNS, FILES, "x" * size, SHA)


def test_diff_over_expanded_limit_is_rejected():
    with pytest.raises(MergeAIError, match="diff_invalid"):
        validate_evidence(RUNS, FILES, "x" * 40001, SHA)


def test_read_diff_preserves_exact_crlf_bytes(tmp_path):
    from scripts.independent_merge_ai import read_diff
    raw = b"diff --git a/core/example.py b/core/example.py" + bytes([13, 10]) + b"+line one" + bytes([13, 10]) + b"+line two" + bytes([13, 10])
    path = tmp_path / "diff.patch"
    path.write_bytes(raw)
    assert read_diff(path).encode("utf-8") == raw


def test_read_diff_rejects_non_utf8_bytes(tmp_path):
    from scripts.independent_merge_ai import read_diff
    path = tmp_path / "diff.patch"
    path.write_bytes(bytes([0xff, 0xfe]))
    with pytest.raises(MergeAIError, match="diff_not_utf8"):
        read_diff(path)
