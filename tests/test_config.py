from medika import config


def test_provider_configuration_uses_relative_fallback_or_explicit_private_path(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    for name in ("MEDIKA_SIMPUL_ENV", "MEDIKA_MODEL_URL", "MEDIKA_MODEL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    fallback = tmp_path / ".env.provider"
    fallback.write_text("MODEL_URL=https://example.invalid/v1\nMODEL_API_KEY=test-fallback-key\n")

    settings = config.Settings.load()
    assert settings.source_env == fallback
    assert settings.base_url == "https://example.invalid/v1"
    assert settings.api_key == "test-fallback-key"
    assert settings.validate_provider()

    explicit = tmp_path / "private-provider.env"
    explicit.write_text("MODEL_URL=https://provider.example.invalid/v1\nMODEL_API_KEY=test-explicit-key\n")
    monkeypatch.setenv("MEDIKA_SIMPUL_ENV", str(explicit))
    settings = config.Settings.load()
    assert settings.source_env == explicit
    assert settings.base_url == "https://provider.example.invalid/v1"
    assert settings.api_key == "test-explicit-key"


def test_directory_live_lookup_configuration_and_secret_redaction(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    for name in (
        "MEDIKA_LIVE_DIRECTORY",
        "MEDIKA_DIRECTORY_SCOPE",
        "MEDIKA_DIRECTORY_TIMEOUT",
        "MEDIKA_GOOGLE_PLACES_API_KEY",
        "MEDIKA_GOOGLE_PLACES_MONTHLY_LIMIT",
        "MEDIKA_GOOGLE_PLACES_DAILY_LIMIT",
        "MEDIKA_MAX_WORKERS",
        "MEDIKA_MAX_QUEUE",
    ):
        monkeypatch.delenv(name, raising=False)

    (tmp_path / ".env").write_text(
        "MEDIKA_LIVE_DIRECTORY=true\n"
        "MEDIKA_DIRECTORY_TIMEOUT=5.5\n"
        "MEDIKA_GOOGLE_PLACES_API_KEY=secret-google-places-token-123\n"
        "MEDIKA_MAX_WORKERS=6\n"
        "MEDIKA_MAX_QUEUE=30\n"
    )

    settings = config.Settings.load()
    assert settings.live_directory is True
    assert settings.directory_scope == "indonesia"
    assert settings.directory_timeout == 5.5
    assert settings.google_places_api_key == "secret-google-places-token-123"
    assert settings.google_places_monthly_limit == 4500
    assert settings.google_places_daily_limit == 150
    assert settings.max_workers == 6
    assert settings.max_queue == 30
    assert "secret-google-places-token-123" not in repr(settings)

    monkeypatch.setenv("MEDIKA_GOOGLE_PLACES_MONTHLY_LIMIT", "4200")
    monkeypatch.setenv("MEDIKA_GOOGLE_PLACES_DAILY_LIMIT", "120")
    monkeypatch.setenv("MEDIKA_DIRECTORY_SCOPE", "Jabodetabek")
    monkeypatch.setenv("MEDIKA_MAX_WORKERS", "99")
    monkeypatch.setenv("MEDIKA_MAX_QUEUE", "2")
    clamped = config.Settings.load()
    assert clamped.google_places_monthly_limit == 4200
    assert clamped.google_places_daily_limit == 120
    assert clamped.directory_scope == "jabodetabek"
    assert clamped.max_workers == 16
    assert clamped.max_queue == 16


def test_allowed_hosts_opt_in_controls_proxy_host_header(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from medika.app import create_app

    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("MEDIKA_ALLOWED_HOSTS", "192.0.2.10, example.local ")
    settings = config.Settings.load()
    assert settings.allowed_hosts == ("192.0.2.10", "example.local")

    with TestClient(create_app(config.Settings(runtime=tmp_path, allowed_hosts=("192.0.2.10",)))) as client:
        assert client.get("/api/health", headers={"Host": "192.0.2.10:8097"}).status_code == 200
        assert client.get("/api/health", headers={"Host": "192.0.2.99:8097"}).status_code == 403

    with TestClient(create_app(config.Settings(runtime=tmp_path))) as default_client:
        assert default_client.get("/api/health", headers={"Host": "192.0.2.10:8097"}).status_code == 403
