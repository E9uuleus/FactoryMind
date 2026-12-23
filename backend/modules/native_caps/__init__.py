"""保留模型配置兼容、协议事件解析与供应商内容安全选项。"""

from .types import (
    DOCUMENT_PARSING_MODES,
    NativeCapabilities,
    capability_enabled,
    normalize_native_capabilities,
)
from .registry import (
    DEEPSEEK_PROVIDER_ID,
    capability_catalog,
    normalize_deepseek_api_base,
    supports_native_capabilities,
)
from .service import (
    build_provider_overrides,
    resolve_native_capabilities,
)

__all__ = [
    "DOCUMENT_PARSING_MODES",
    "DEEPSEEK_PROVIDER_ID",
    "NativeCapabilities",
    "build_provider_overrides",
    "capability_catalog",
    "capability_enabled",
    "normalize_deepseek_api_base",
    "normalize_native_capabilities",
    "resolve_native_capabilities",
    "supports_native_capabilities",
]
