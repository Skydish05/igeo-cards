import pytest

from app.config import Settings


def test_default_aws_region_is_sydney(monkeypatch: pytest.MonkeyPatch):
    # The Free plan account can only use Sydney, so a missing AWS_REGION must not
    # fall back to Seoul, where every S3 call would be refused.
    monkeypatch.delenv("AWS_REGION", raising=False)
    settings = Settings(
        _env_file=None,
        jwt_secret="x" * 32,
        s3_bucket="igeo-cards-test",
        gemini_api_key="test-key",
    )
    assert settings.aws_region == "ap-southeast-2"
