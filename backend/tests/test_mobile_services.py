from types import SimpleNamespace

from routers import mobile_services as ms


def test_webhook_path():
    assert ms.webhook_path(SimpleNamespace(id=7), "abc") == "/api/proxy/webhooks/jellyfin/7?api_key=abc"


def _settings(**kw):
    base = {f"{k}_{f}": None for k in ("radarr", "sonarr") for f in ("url", "token", "quality_profile", "root_folder", "tags")}
    base["sonarr_season_folder"] = True
    base.update(kw)
    return SimpleNamespace(**base)


def test_arr_out_never_returns_the_token():
    s = _settings(radarr_url="http://radarr:7878", radarr_token="secret", radarr_quality_profile=4, radarr_root_folder="/movies")
    out = ms._arr_out(s, "radarr")
    assert out == {"configured": True, "url": "http://radarr:7878", "quality_profile": 4, "root_folder": "/movies", "tags": []}
    assert "secret" not in str(out)


def test_arr_out_unconfigured_and_season_folder():
    out = ms._arr_out(_settings(sonarr_url="http://sonarr:8989"), "sonarr")
    assert out["configured"] is False
    assert out["season_folder"] is True
