"""infra/server/put_metrics.py: the numbers behind the disk, memory and
certificate alarms (infra/terraform/monitoring.tf)."""

import datetime as dt
import importlib.util
import os
import re
import ssl
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "put_metrics", ROOT / "infra" / "server" / "put_metrics.py"
)
put_metrics = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(put_metrics)

MEMINFO = """\
MemTotal:        4000000 kB
MemFree:          200000 kB
MemAvailable:    1000000 kB
Buffers:           10000 kB
SwapTotal:       2000000 kB
SwapFree:        1500000 kB
"""


def test_memory_counts_page_cache_as_available():
    memory, swap = put_metrics.memory_percents(MEMINFO)
    # (4,000,000 - 1,000,000) / 4,000,000, not (4,000,000 - 200,000) / ...
    assert memory == pytest.approx(75.0)
    assert swap == pytest.approx(25.0)


def test_no_swap_is_zero_percent():
    meminfo = "MemTotal: 100 kB\nMemAvailable: 50 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
    assert put_metrics.memory_percents(meminfo) == (50.0, 0.0)


def test_disk_matches_df():
    # 1000 blocks, 400 free, of which 50 are reserved for root: df shows
    # 600 used / (600 + 350) = 63%.
    st = os.statvfs_result((4096, 4096, 1000, 400, 350, 0, 0, 0, 0, 255))
    assert put_metrics.disk_percent(st) == pytest.approx(100 * 600 / 950)


def test_cert_days_left(monkeypatch):
    class FakeTLS:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def getpeercert(self):
            return {"notAfter": "Jan 31 00:00:00 2027 GMT"}

    class FakeContext:
        def wrap_socket(self, sock, server_hostname):
            assert server_hostname == "igeocards.com"
            return FakeTLS()

    monkeypatch.setattr(put_metrics.socket, "create_connection", lambda *a, **k: FakeTLS())
    monkeypatch.setattr(put_metrics.ssl, "create_default_context", lambda: FakeContext())
    now = dt.datetime(2027, 1, 21, tzinfo=dt.UTC)
    assert put_metrics.cert_days_left("igeocards.com", now) == pytest.approx(10.0)


class FakeResponse:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        return self._body


def test_site_up_when_health_says_ok(monkeypatch):
    seen = []

    def urlopen(url, timeout):
        seen.append(url)
        return FakeResponse(200, b'{"status":"ok","version":"abc"}')

    monkeypatch.setattr(put_metrics.urllib.request, "urlopen", urlopen)
    assert put_metrics.site_up("https://igeocards.com/health")
    assert seen == ["https://igeocards.com/health"]


def test_site_up_retries_through_a_deploy_restart(monkeypatch):
    answers = iter([OSError("502 Bad Gateway"), FakeResponse(200, b'{"status":"ok"}')])

    def urlopen(url, timeout):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(put_metrics.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(put_metrics.time, "sleep", lambda s: None)
    assert put_metrics.site_up("https://igeocards.com/health")


def test_site_down_after_every_try_fails(monkeypatch):
    calls = []

    def urlopen(url, timeout):
        calls.append(url)
        return FakeResponse(200, b"<html>not the API</html>")

    monkeypatch.setattr(put_metrics.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(put_metrics.time, "sleep", lambda s: None)
    assert not put_metrics.site_up("https://igeocards.com/health", attempts=3)
    assert len(calls) == 3


def test_a_failed_certificate_check_still_sends_the_other_metrics(monkeypatch):
    def fail(*args, **kwargs):
        raise ssl.SSLCertVerificationError("certificate has expired")

    monkeypatch.setattr(put_metrics, "cert_days_left", fail)
    monkeypatch.setattr(put_metrics, "site_up", lambda url: False)
    data = put_metrics.collect("igeocards.com")
    # No CertDaysLeft: the alarm treats missing data as breaching.
    assert [m["MetricName"] for m in data] == [
        "SiteUp",
        "MemoryUsedPercent",
        "SwapUsedPercent",
        "DiskUsedPercent",
    ]
    assert data[0]["Value"] == 0.0


def test_namespace_matches_terraform_and_iam():
    tf = (ROOT / "infra" / "terraform" / "monitoring.tf").read_text()
    assert f'metrics_namespace = "{put_metrics.NAMESPACE}"' in tf
    iam = (ROOT / "infra" / "terraform" / "iam.tf").read_text()
    assert "values   = [local.metrics_namespace]" in iam


def test_every_alarmed_metric_is_sent(monkeypatch):
    monkeypatch.setattr(put_metrics, "cert_days_left", lambda *a: 60.0)
    monkeypatch.setattr(put_metrics, "site_up", lambda url: True)
    sent = {m["MetricName"] for m in put_metrics.collect("igeocards.com")}
    tf = (ROOT / "infra" / "terraform" / "monitoring.tf").read_text()
    alarmed = set(
        re.findall(r'namespace\s+= local\.metrics_namespace\s+metric_name\s+= "(\w+)"', tf)
    )
    assert alarmed == {"SiteUp", "DiskUsedPercent", "MemoryUsedPercent", "CertDaysLeft"}
    assert alarmed <= sent


def test_bootstrap_installs_the_timer():
    bootstrap = (ROOT / "infra" / "server" / "bootstrap.sh").read_text()
    assert "systemctl enable --now igeo-cards-metrics.timer" in bootstrap
    service = (ROOT / "infra" / "server" / "igeo-cards-metrics.service").read_text()
    # Runs as a throwaway unprivileged user, from the deployed checkout.
    assert "DynamicUser=yes" in service
    assert "/opt/igeo-cards/repo/infra/server/put_metrics.py" in service
    assert "IGEO_DOMAIN=igeocards.com" in service
