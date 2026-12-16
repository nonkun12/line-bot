from scripts.run_local_autonomous_development import _configure_mac_models


def test_mac_ollama_defaults_task_model_to_qwen14b():
    env = {"RSI_MODEL_PROVIDER": "ollama"}
    assert _configure_mac_models(env) is None
    assert env["RSI_LOCAL_TASK_MODEL_NAME"] == "qwen3:14b"
    assert env["RSI_LOCAL_MODEL_NAME"] == "gemma4:12b"


def test_mac_ollama_preserves_explicit_task_model_override():
    env = {
        "RSI_MODEL_PROVIDER": "ollama",
        "RSI_LOCAL_TASK_MODEL_NAME": "lfm3:1.7b-qad-q4_0",
    }
    assert _configure_mac_models(env) is None
    assert env["RSI_LOCAL_TASK_MODEL_NAME"] == "lfm3:1.7b-qad-q4_0"


def test_groq_default_is_not_silently_replaced_with_ollama():
    env = {
        "RSI_GROQ_FREE_TIER_CONFIRMED": "true",
        "GROQ_API_KEY": "test-key",
    }
    assert _configure_mac_models(env) is None
    assert env["RSI_MODEL_PROVIDER"] == "groq"
    assert "RSI_LOCAL_TASK_MODEL_NAME" not in env
