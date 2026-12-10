import pytest

from app.config import Settings


def test_default_aws_region_is_seoul(monkeypatch: pytest.MonkeyPatch):
    # The org's region SCP allows only a few regions, Seoul among them, so a
    # missing AWS_REGION must fall back to Seoul and not to a refused region.
    monkeypatch.delenv("AWS_REGION", raising=False)
    settings = Settings(
        _env_file=None,
        jwt_secret="x" * 32,
        s3_bucket="igeo-cards-test",
        gemini_api_key="test-key",
    )
    assert settings.aws_region == "ap-northeast-2"
