"""共享模型元数据与管理员总览测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException

from backend.modules.providers import model_registry
from backend.modules.config.schema import AppConfig, ModelEntry, ProviderConfig

_normalize_alias = model_registry.normalize_alias
_normalize_daily_limit = model_registry.normalize_daily_limit


def _ensure_alias_unique(config, **kwargs):
    return model_registry.ensure_alias_unique(config.providers, **kwargs)
from backend.modules.multiuser.effective import (
    SHARED_MODEL_DISPLAY_NAME,
    list_shared_models,
)


def _config_with(*entries: tuple[str, ModelEntry]) -> AppConfig:
    """按 (provider_id, entry) 组装一份最小配置。"""
    providers: dict[str, ProviderConfig] = {}
    for provider_id, entry in entries:
        provider = providers.get(provider_id)
        if provider is None:
            provider = ProviderConfig(name=provider_id)
            providers[provider_id] = provider
        provider.models.append(entry)
    return AppConfig(providers=providers)


# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------


def test_normalize_alias_strips_and_limits():
    assert _normalize_alias("  GLM-4 Plus  ") == "GLM-4 Plus"
    assert _normalize_alias("   ") is None
    assert _normalize_alias(None) is None

    with pytest.raises(HTTPException) as exc:
        _normalize_alias("x" * 41)
    assert exc.value.status_code == 400


def test_normalize_daily_limit_treats_zero_as_unlimited():
    assert _normalize_daily_limit(None) is None
    assert _normalize_daily_limit(0) is None
    assert _normalize_daily_limit(-5) is None
    assert _normalize_daily_limit(200) == 200


# ---------------------------------------------------------------------------
# 别名唯一性
# ---------------------------------------------------------------------------


def test_alias_conflict_across_providers_is_rejected():
    config = _config_with(
        ("zhipu", ModelEntry(id="glm-4", shared=True, shared_alias="共享 GLM")),
    )
    with pytest.raises(HTTPException) as exc:
        _ensure_alias_unique(
            config,
            provider_id="openai",
            model_id="gpt-4o",
            alias="共享 GLM",
        )
    assert exc.value.status_code == 409


def test_alias_of_self_is_allowed():
    """更新自身别名时不应与自己冲突。"""
    config = _config_with(
        ("zhipu", ModelEntry(id="glm-4", shared=True, shared_alias="共享 GLM")),
    )
    _ensure_alias_unique(
        config,
        provider_id="zhipu",
        model_id="glm-4",
        alias="共享 GLM",
    )


def test_alias_conflict_inside_same_batch_is_rejected():
    """同一次批量提交里两个条目用了同一个别名，也要拒绝。"""
    config = AppConfig(providers={})
    pending = [("zhipu", "glm-4", "同名"), ("zhipu", "glm-4-air", "同名")]
    with pytest.raises(HTTPException) as exc:
        _ensure_alias_unique(
            config,
            provider_id="zhipu",
            model_id="glm-4",
            alias="同名",
            pending=pending,
        )
    assert exc.value.status_code == 409


def test_unshared_entries_do_not_block_alias():
    """未共享的条目不占用别名，不参与冲突判定。"""
    config = _config_with(
        ("zhipu", ModelEntry(id="glm-4", shared=False, shared_alias="共享 GLM")),
    )
    _ensure_alias_unique(
        config,
        provider_id="openai",
        model_id="gpt-4o",
        alias="共享 GLM",
    )


# ---------------------------------------------------------------------------
# list_shared_models
# ---------------------------------------------------------------------------


def test_list_shared_models_filters_and_hides_keys(monkeypatch):
    config = _config_with(
        (
            "zhipu",
            ModelEntry(id="glm-4", shared=True, shared_alias="共享 GLM", user_daily_limit=100),
        ),
        ("zhipu", ModelEntry(id="glm-3", shared=False)),
        ("zhipu", ModelEntry(id="glm-4v", shared=True, enabled=False, shared_alias="停用的")),
    )
    config.providers["zhipu"].api_key = "test-placeholder"

    from backend.modules.config import loader as loader_module

    monkeypatch.setattr(loader_module.config_loader, "config", config, raising=False)

    items = list_shared_models()

    assert [item["model"] for item in items] == ["glm-4"]
    assert items[0]["alias"] == "共享 GLM"
    assert items[0]["daily_limit"] == 100
    assert "test-placeholder" not in str(items)


def test_list_shared_models_alias_falls_back_to_id(monkeypatch):
    config = _config_with(("zhipu", ModelEntry(id="glm-4", shared=True)))

    from backend.modules.config import loader as loader_module

    monkeypatch.setattr(loader_module.config_loader, "config", config, raising=False)

    items = list_shared_models()
    assert items[0]["alias"] == "glm-4"


def test_list_shared_models_anonymize_hides_upstream(monkeypatch):
    """普通用户视图脱敏：真实供应商名与共享备注不下发，统一展示为「内置模型」。"""
    config = _config_with(
        ("newbi", ModelEntry(id="grok-4.6", shared=True, shared_note="好友只读模型")),
    )
    config.providers["newbi"].name = "newbi"

    from backend.modules.config import loader as loader_module

    monkeypatch.setattr(loader_module.config_loader, "config", config, raising=False)

    anonymized = list_shared_models(anonymize=True)
    assert anonymized[0]["provider_name"] == SHARED_MODEL_DISPLAY_NAME
    assert anonymized[0]["note"] == ""

    # 管理员总览不脱敏：保留真实供应商名与共享备注
    admin_view = list_shared_models()
    assert admin_view[0]["provider_name"] == "newbi"
    assert admin_view[0]["note"] == "好友只读模型"
