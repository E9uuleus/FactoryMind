"""保留旧配置读取和协议兼容，已移除原生文件上传。"""

from backend.modules.config.schema import (
    DEFAULT_MODEL_ID,
    build_default_provider_config,
)


def test_deepseek_default_model_has_native_capabilities():
    """新装默认的 DeepSeek 模型应直接带上全部原生能力。"""
    provider = build_default_provider_config()
    model = provider.find_model(DEFAULT_MODEL_ID)
    assert model is not None
    caps = model.native_capabilities
    assert caps.web_search and caps.read_url and caps.safety_check
    assert caps.asr and caps.tts
    assert caps.document_parsing == "rich"


def test_supports_native_capabilities_has_no_model_whitelist():
    from backend.modules.native_caps.registry import supports_native_capabilities

    assert supports_native_capabilities("deepseek", "deepseek-v4-pro") is True
    assert supports_native_capabilities("deepseek", "any-model") is True
    assert supports_native_capabilities("custom_openai", "ds-v4.1-flash") is True
    assert supports_native_capabilities("", "ds-v4.1-flash") is False
