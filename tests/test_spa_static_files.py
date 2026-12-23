"""S6 只允许独立 Demo 的构建入口与哈希资源，绝不回落到旧页面。"""

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app


@pytest.mark.parametrize(
    "path",
    ["/classic", "/index.html", "/login", "/settings", "/settings/model", "/settings/general",
     "/setup/demo", "/assets/js/definitely-missing.js", "/api/definitely-missing"],
)
def test_desktop_pages_and_spa_fallback_are_not_served(path):
    for mode in ("demo", "integration"):
        response = TestClient(create_app(mode)).get(path)
        assert response.status_code == 404
        assert "text/html" not in response.headers.get("content-type", "")


def test_only_demo_accepts_the_factorymind_build(tmp_path, monkeypatch):
    from backend.api import workbench

    monkeypatch.setattr(workbench, "BUILD", tmp_path)
    index = tmp_path / "index.html"
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app-v1.js").write_text("window.loaded = true")
    index.write_text("<title>CountBot</title>")
    demo = TestClient(create_app("demo"))
    core = TestClient(create_app("integration"))
    assert demo.get("/").status_code == demo.get("/assets/app-v1.js").status_code == 404
    index.write_text('<meta name="application-name" content="FactoryMind">')
    assert demo.get("/").status_code == demo.get("/assets/app-v1.js").status_code == 200
    assert core.get("/").status_code == core.get("/assets/app-v1.js").status_code == 404
    for path in ("/assets/js/app-v1.js", "/assets/..%5Cindex.html", "/assets/missing.css"):
        assert demo.get(path).status_code == 404
