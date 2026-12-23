"""仅解析调用方已选定的模型配置。禁止自动添加服务端工具。"""

from .registry import supports_native_capabilities
from .types import NativeCapabilities, normalize_native_capabilities


def resolve_native_capabilities(provider_id, model, override=None) -> NativeCapabilities:
    if override is None or not supports_native_capabilities(provider_id, model):
        return NativeCapabilities()
    return normalize_native_capabilities(override)


def build_provider_overrides(*, provider_id, model, capabilities=None, **_):
    if supports_native_capabilities(provider_id, model) and capabilities and capabilities.safety_check:
        return {"safety_check": {"level": "high"}}
    return {}
