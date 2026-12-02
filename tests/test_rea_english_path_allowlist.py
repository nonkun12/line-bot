"""Keep the REA allowlist narrow while admitting reviewed English agent code."""
from scripts.rea_readonly_scanner import _is_allowed_path


def test_reviewed_english_agent_subtree_is_allowed():
    assert _is_allowed_path("agents/english/core_vocabulary.py")
    assert _is_allowed_path("agents/english/quiz.py")


def test_other_agent_paths_remain_blocked():
    assert not _is_allowed_path("agents/router.py")
    assert not _is_allowed_path("agents/other/core.py")
    assert not _is_allowed_path("agents/englishish/core.py")
    assert not _is_allowed_path("agents/videoish/core.py")


def test_reviewed_video_agent_subtree_is_allowed():
    assert _is_allowed_path("agents/video/renderer.py")
    assert _is_allowed_path("agents/video/cli.py")


def test_unreviewed_agent_subtrees_remain_blocked():
    assert not _is_allowed_path("agents/router.py")
    assert not _is_allowed_path("agents/audio/renderer.py")
