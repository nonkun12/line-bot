"""Keep video agent REA exceptions exact-path scoped."""
from scripts.rea_readonly_scanner import _is_allowed_path


def test_only_reviewed_video_agent_entrypoints_are_allowed():
    assert _is_allowed_path("agents/video/english_short.py")
    assert _is_allowed_path("agents/video/node.py")


def test_unreviewed_video_and_other_agent_paths_remain_blocked():
    assert not _is_allowed_path("agents/video/renderer.py")
    assert not _is_allowed_path("agents/video/subdir/node.py")
    assert not _is_allowed_path("agents/router.py")
    assert not _is_allowed_path("agents/other/core.py")
