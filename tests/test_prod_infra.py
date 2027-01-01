"""Guards on the production stack's config (infra/docker-compose.prod.yml and
infra/nginx/). They check the security and reliability decisions in
docs/ARCHITECTURE.md, so a later edit can't silently undo one."""

import re
from pathlib import Path

import pytest
import yaml

INFRA = Path(__file__).resolve().parent.parent / "infra"
COMPOSE = yaml.safe_load((INFRA / "docker-compose.prod.yml").read_text())
SERVICES = COMPOSE["services"]
NGINX = (INFRA / "nginx" / "igeo-cards.conf").read_text()
DEPLOY_SCRIPT = (INFRA / "server" / "deploy.sh").read_text()
DEPLOY_WORKFLOW = (INFRA.parent / ".github" / "workflows" / "deploy.yml").read_text()

LONG_RUNNING = [name for name, svc in SERVICES.items() if "profiles" not in svc]


def test_only_nginx_publishes_ports():
    published = {name for name, svc in SERVICES.items() if svc.get("ports")}
    assert published == {"nginx"}
    assert SERVICES["nginx"]["ports"] == ["80:80", "443:443"]


@pytest.mark.parametrize("name", LONG_RUNNING)
def test_long_running_services_restart(name):
    assert SERVICES[name]["restart"] == "unless-stopped"


@pytest.mark.parametrize("name", list(SERVICES))
def test_every_service_has_a_memory_limit(name):
    # Out of memory is the likeliest outage on one box (ARCHITECTURE.md).
    assert SERVICES[name].get("mem_limit")


def test_api_trusts_forwarded_headers_only_from_nginx():
    nginx_ip = SERVICES["nginx"]["networks"]["default"]["ipv4_address"]
    assert SERVICES["api"]["environment"]["FORWARDED_ALLOW_IPS"] == nginx_ip


@pytest.mark.parametrize("name", ["model_service", "db", "embed_words"])
def test_secrets_reach_only_the_api(name):
    env = str(SERVICES[name].get("environment", {}))
    assert "JWT_SECRET" not in env
    assert "GEMINI_API_KEY" not in env


def test_api_runs_in_production_mode():
    # development turns on FastAPI's debug tracebacks.
    assert SERVICES["api"]["environment"]["APP_ENV"] == "production"


def test_nginx_allows_phone_photos():
    assert re.search(r"client_max_body_size 6m;", NGINX)


@pytest.mark.parametrize(
    ("location", "zone", "rate"),
    [("location /auth/", "auth", "10r/m"), ("location = /cards/from-photo", "upload", "20r/m")],
)
def test_nginx_rate_limits(location, zone, rate):
    assert re.search(rf"limit_req_zone \$binary_remote_addr zone={zone}:\S+ rate={rate};", NGINX)
    block = NGINX.split(location, 1)[1].split("}", 1)[0]
    assert f"limit_req zone={zone} " in block


def test_nginx_redirects_http_to_https():
    http_block = NGINX.split("listen 80;", 1)[1].split("\n}\n", 1)[0]
    assert "return 301 https://" in http_block
    assert "proxy_pass" not in http_block


def test_api_reports_the_image_tag_as_its_version():
    # The deploy smoke test compares /health's version with the deployed SHA.
    assert SERVICES["api"]["environment"]["GIT_SHA"] == "${IMAGE_TAG:?}"


def test_production_requires_an_invite_code():
    # Fail closed: a missing parameter stops the deploy instead of opening sign-up.
    assert SERVICES["api"]["environment"]["REGISTRATION_INVITE_CODE"] == (
        "${REGISTRATION_INVITE_CODE:?}"
    )
    assert "REGISTRATION_INVITE_CODE" in (INFRA / "server" / "fetch_env.py").read_text()


def test_the_server_runs_the_deploy_script_of_the_deployed_commit():
    # Started from the old checkout, bash would keep running the old script: new
    # steps skipped on their first deploy, and a rollback running missing ones.
    command = next(line for line in DEPLOY_WORKFLOW.splitlines() if "{commands:" in line)
    steps = [command.index(step) for step in ("fetch --quiet", "checkout --quiet", "bash ")]
    assert steps == sorted(steps)
    # "&&", so a failed checkout stops the deploy instead of running the old script.
    assert command.count("&&") == 2


def test_every_deploy_syncs_thumbnails_after_the_migrations():
    # The API migrates on start, so the job must come after "up" or its column
    # may not exist yet.
    assert DEPLOY_SCRIPT.index("up -d --wait") < DEPLOY_SCRIPT.index("app.sync_thumbnails")


def test_nginx_caches_and_compresses_only_static_files():
    static = re.search(r"location /static/ \{(.*?)\n    \}", NGINX, re.S)[1]
    assert "expires 1y;" in static and "gzip on;" in static
    # An add_header in a location drops the server's own, here HSTS.
    assert "add_header " not in re.sub(r"#.*", "", static)
    # Compressing a response that holds a token can leak it (BREACH).
    assert re.sub(r"#.*", "", NGINX).count("gzip on;") == 1


def test_a_deploy_applies_a_changed_nginx_config():
    # A mount of the single file keeps showing the old one after a checkout, and
    # Compose doesn't restart Nginx for it: the deploy would succeed without it.
    assert "./nginx:/etc/nginx/conf.d:ro" in SERVICES["nginx"]["volumes"]
    started = DEPLOY_SCRIPT.index("up -d --wait")
    tested = DEPLOY_SCRIPT.index("exec -T nginx nginx -t")
    reloaded = DEPLOY_SCRIPT.index("exec -T nginx nginx -s reload")
    assert started < tested < reloaded < DEPLOY_SCRIPT.index("https://igeocards.com/health")
