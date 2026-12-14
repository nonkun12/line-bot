import json
import pytest
from scripts.independent_merge_ai import MergeAIError, decide, validate_evidence

SHA="a"*40
NAMES=("Pytest","AI Code Review","Python syntax scan","REA Independent Verification")
RUNS=[{"name":n,"head_sha":SHA,"status":"completed","conclusion":"success","created_at":"2026-12-14T10:00:00Z"} for n in NAMES]
FILES=["core/example.py"]
DIFF="diff --git a/core/example.py b/core/example.py\n+safe change\n"

def test_exact_sha_and_all_checks_required(): validate_evidence(RUNS,FILES,DIFF,SHA)

@pytest.mark.parametrize("runs,files,diff,sha",[
 (RUNS[:-1],FILES,DIFF,SHA),
 ([{**r,"head_sha":"b"*40} for r in RUNS],FILES,DIFF,SHA),
 ([{**r,"conclusion":"failure"} if r["name"]=="Pytest" else r for r in RUNS],FILES,DIFF,SHA),
 (RUNS,[".github/workflows/x.yml"],DIFF,SHA),
 (RUNS,["secrets/token"],DIFF,SHA),
 (RUNS,["../outside.py"],DIFF,SHA),
 (RUNS,FILES,"",SHA),
])
def test_bad_evidence_fails_closed(runs,files,diff,sha):
    with pytest.raises(MergeAIError): validate_evidence(runs,files,diff,sha)

def test_model_endpoint_must_be_loopback():
    with pytest.raises(MergeAIError,match="non_loopback"): decide(RUNS,FILES,DIFF,SHA,"https://example.com")

def test_model_decision_is_read_only_and_separate(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def read(self,n): return json.dumps({"message":{"content":json.dumps({"decision":"APPROVE_MERGE","reason_code":"checks_and_diff_verified"})}}).encode()
    def fake(req,timeout):
        assert "gemma3:4b" in req.data.decode()
        return Response()
    monkeypatch.setattr("urllib.request.urlopen",fake)
    result=decide(RUNS,FILES,DIFF,SHA)
    assert result["model"]=="gemma3:4b" and result["merge_executed"] is False
