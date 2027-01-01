from scripts.universal_app_builder import normalize_repo_name, parse_json, isolated_test_environment, parse_project_requirements, safe_relative_path, slugify, validate_files


def test_parse_json_scans_embedded_objects_without_looping():
    result = parse_json('note {not valid} then {"files": [], "summary": "ok"}')
    assert result["summary"] == "ok"


def test_slugify_prefers_stable_todo_repository_name():
    assert slugify("TODO管理Webアプリを作って") == "ai-todo-app"


def test_normalize_repo_name_rejects_unsafe_characters():
    assert normalize_repo_name(" ai todo / app ") == "ai-todo-app"


def test_relative_paths_never_allow_traversal_or_hidden_control_files():
    assert safe_relative_path("app.py") is True
    assert safe_relative_path("../app.py") is False
    assert safe_relative_path(".github/workflows/x.yml") is False
    assert safe_relative_path(".env") is False


def test_validate_files_requires_safe_supported_new_files_only():
    valid, _, files = validate_files([
        {"path": "app.py", "content": "print('ok')"},
        {"path": "run.py", "content": "print('run')"},
        {"path": "README.md", "content": "# app"},
        {"path": "requirements.txt", "content": "pytest"},
        {"path": "tests/test_app.py", "content": "def test_ok(): pass"},
    ])
    assert valid is True
    assert len(files) == 5

    invalid, reason, _ = validate_files([
        {"path": "app.py", "content": "print('ok')"},
        {"path": "README.exe", "content": "no"},
    ])
    assert invalid is False
    assert "unsafe path" in reason


def test_validate_files_requires_complete_runnable_project_manifest():
    valid, _, _ = validate_files([
        {"path": "app.py", "content": "print('ok')"},
        {"path": "run.py", "content": "print('run')"},
        {"path": "README.md", "content": "# app"},
        {"path": "requirements.txt", "content": "pytest"},
        {"path": "tests/test_app.py", "content": "def test_ok(): pass"},
    ])
    assert valid is True


def test_validate_files_rejects_partial_app_without_manifest_or_tests():
    valid, reason, _ = validate_files([
        {"path": "app.py", "content": "print('ok')"},
        {"path": "README.md", "content": "# app"},
    ])
    assert valid is False
    assert "required project files missing" in reason or "pytest file" in reason


def test_validate_files_requires_single_user_entrypoint():
    valid, reason, _ = validate_files([
        {"path": "app.py", "content": "print('ok')"},
        {"path": "README.md", "content": "# app"},
        {"path": "requirements.txt", "content": "pytest"},
        {"path": "tests/test_app.py", "content": "def test_ok(): pass"},
    ])
    assert valid is False
    assert "run.py entrypoint" in reason



def test_project_requirements_allow_flask_sqlalchemy_and_pytest():
    packages, detail = parse_project_requirements(
        "Flask\nFlask-SQLAlchemy\nSQLAlchemy==2.0.36\npytest"
    )
    assert detail == "ok"
    assert packages == ["flask", "flask-sqlalchemy", "sqlalchemy==2.0.36", "pytest"]


def test_project_requirements_reject_urls_options_and_unapproved_packages():
    for requirement in ("-r other.txt", "evil-package", "git+https://example.invalid/pkg.git"):
        packages, detail = parse_project_requirements(requirement)
        assert packages is None
        assert detail != "ok"


def test_project_requirements_add_pytest_when_omitted():
    packages, detail = parse_project_requirements("Flask-SQLAlchemy")
    assert detail == "ok"
    assert packages == ["flask-sqlalchemy", "pytest"]



def test_isolated_test_environment_excludes_ci_credentials(monkeypatch):
    monkeypatch.setenv("APP_GITHUB_TOKEN", "secret")
    monkeypatch.setenv("GROQ_API_KEY", "secret")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    env = isolated_test_environment()
    assert "APP_GITHUB_TOKEN" not in env
    assert "GROQ_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert env["PYTHONNOUSERSITE"] == "1"


def test_compact_failure_context_keeps_actionable_flask_error_only():
    from scripts.universal_app_builder import compact_failure_context

    raw = ("noise\n" * 500) + "E AttributeError: 'Flask' object has no attribute 'before_first_request'\n"
    compact = compact_failure_context(raw)
    assert "before_first_request" in compact
    assert len(compact) <= 3200



def test_flask3_compatibility_check_detects_removed_lifecycle_hooks(tmp_path):
    from scripts.universal_app_builder import find_flask3_incompatibilities

    (tmp_path / "app.py").write_text(
        "def create_app(app):\n    app.before_first_request(init_db)\n",
        encoding="utf-8",
    )
    findings = find_flask3_incompatibilities(tmp_path)
    assert len(findings) == 1
    assert "before_first_request" in findings[0]


def test_flask3_compatibility_check_allows_current_initialization(tmp_path):
    from scripts.universal_app_builder import find_flask3_incompatibilities

    (tmp_path / "app.py").write_text(
        "def create_app(app):\n    with app.app_context():\n        init_db()\n",
        encoding="utf-8",
    )
    assert find_flask3_incompatibilities(tmp_path) == []


def test_parse_json_rejects_input_without_json_object():
    import pytest

    with pytest.raises(ValueError, match="does not contain a JSON object"):
        parse_json("not a json object")

from scripts.universal_app_builder import github_api
def test_github_api_http_error_preserves_status_body_and_cause(monkeypatch):
    import io
    from urllib.error import HTTPError

    from scripts import universal_app_builder

    error = HTTPError(
        "https://api.github.com/repos/example/project",
        403,
        "Forbidden",
        hdrs=None,
        fp=io.BytesIO(b'{"message":"denied"}'),
    )

    def raise_http_error(*args, **kwargs):
        raise error

    monkeypatch.setattr(universal_app_builder.urlrequest, "urlopen", raise_http_error)

    try:
        github_api("/repos/example/project", "test-token")
    except RuntimeError as exc:
        assert str(exc) == 'GitHub API HTTP 403: {"message":"denied"}'
        assert exc.__cause__ is error
    else:
        raise AssertionError("github_api must translate HTTPError to RuntimeError")
