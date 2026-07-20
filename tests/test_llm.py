import pytest

from wechat_autoreply.application.llm import (
    OpenAICompatibleLLM,
    OpenAICompatibleSettings,
    redact_sensitive_text,
)


def test_redacts_verification_code_phone_and_token() -> None:
    source = "验证码: 123456，手机号 13800138000，api_key=secret-value"

    result = redact_sensitive_text(source)

    assert "123456" not in result
    assert "13800138000" not in result
    assert "secret-value" not in result
    assert result.count("[已脱敏]") == 3


def test_limits_and_normalizes_generated_reply() -> None:
    reply = "  你好\n\n" + "答" * 500

    result = OpenAICompatibleLLM._limit_reply(reply)

    assert result.startswith("你好")
    assert len(result) == 400


def test_model_endpoint_requires_https_except_localhost() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        OpenAICompatibleSettings(base_url="http://example.com/v1", api_key="key", model="model")

    settings = OpenAICompatibleSettings(
        base_url="http://127.0.0.1:11434/v1", api_key="key", model="model"
    )

    assert settings.model == "model"
