from app.direct import local_api_key


def test_local_credential_accepts_api_key_alias_and_prefers_azure_name(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("API_KEY", "legacy-local-key")
    assert local_api_key("local") == "legacy-local-key"

    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-local-key")
    assert local_api_key("local") == "azure-local-key"
    assert local_api_key("azure") == ""
