from datetime import timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import User
from app.security import ALGORITHM, create_access_token, verify_password

EMAIL = "learner@example.com"
PASSWORD = "correct horse battery"


def register(client: TestClient, email: str = EMAIL, password: str = PASSWORD):
    return client.post("/auth/register", json={"email": email, "password": password})


def login(client: TestClient, email: str = EMAIL, password: str = PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


def get_me(client: TestClient, token: str):
    return client.get("/me", headers={"Authorization": f"Bearer {token}"})


def test_register_login_and_me(client: TestClient):
    registered = register(client)
    assert registered.status_code == 201
    assert registered.json()["email"] == EMAIL

    logged_in = login(client)
    assert logged_in.status_code == 200
    assert logged_in.json()["token_type"] == "bearer"

    me = get_me(client, logged_in.json()["access_token"])
    assert me.status_code == 200
    assert me.json() == {"email": EMAIL}


@pytest.mark.parametrize("second_email", [EMAIL, EMAIL.upper()])
def test_duplicate_email_returns_409(client: TestClient, second_email: str):
    register(client)

    response = register(client, email=second_email)

    assert response.status_code == 409


def test_wrong_password_and_unknown_email_get_the_same_401(client: TestClient):
    register(client)

    wrong_password = login(client, password="not the password")
    unknown_email = login(client, email="nobody@example.com")

    assert wrong_password.status_code == unknown_email.status_code == 401
    # Identical bodies, so the response doesn't reveal which emails have accounts.
    assert wrong_password.json() == unknown_email.json()


def test_plain_password_is_never_stored(client: TestClient, db_session: Session):
    register(client)

    user = db_session.scalar(select(User).where(User.email == EMAIL))
    assert PASSWORD not in user.password_hash
    assert user.password_hash.startswith("$argon2id$")
    assert verify_password(user.password_hash, PASSWORD)
    # And not in any other column either.
    row = db_session.execute(text("SELECT * FROM users WHERE id = :id"), {"id": user.id}).one()
    assert all(PASSWORD not in str(value) for value in row)


def test_expired_token_is_rejected(client: TestClient):
    user_id = register(client).json()["id"]
    token = create_access_token(user_id, expires_delta=timedelta(seconds=-1))

    assert get_me(client, token).status_code == 401


def test_tampered_payload_is_rejected(client: TestClient):
    register(client)
    other_id = register(client, email="other@example.com").json()["id"]
    header, _, signature = login(client).json()["access_token"].split(".")
    # Swap in another user's id but keep the original signature.
    forged_payload = jwt.utils.base64url_encode(f'{{"sub":"{other_id}","exp":9999999999}}'.encode())

    response = get_me(client, f"{header}.{forged_payload.decode()}.{signature}")

    assert response.status_code == 401


def test_token_signed_with_another_secret_is_rejected(client: TestClient):
    user_id = register(client).json()["id"]
    token = jwt.encode(
        {"sub": str(user_id), "exp": 9999999999},
        "an-attacker-secret-that-is-32-chars-long",
        algorithm=ALGORITHM,
    )

    assert get_me(client, token).status_code == 401


def test_unsigned_alg_none_token_is_rejected(client: TestClient):
    user_id = register(client).json()["id"]
    token = jwt.encode({"sub": str(user_id), "exp": 9999999999}, key=None, algorithm="none")

    assert get_me(client, token).status_code == 401


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic dXNlcjpwYXNz"}])
def test_missing_token_is_rejected(client: TestClient, headers: dict[str, str]):
    response = client.get("/me", headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_token_of_deleted_user_is_rejected(client: TestClient, db_session: Session):
    register(client)
    token = login(client).json()["access_token"]
    db_session.execute(text("DELETE FROM users"))

    assert get_me(client, token).status_code == 401


def test_closed_registration_refuses_signups_but_not_logins(client: TestClient):
    register(client)  # an account made while registration was open
    closed = get_settings().model_copy(update={"registration_open": False})
    client.app.dependency_overrides[get_settings] = lambda: closed

    refused = register(client, email="new@example.com")

    assert refused.status_code == 403
    assert refused.json() == {"detail": "Registration is closed"}
    assert login(client).status_code == 200


def use_settings(client: TestClient, **update):
    settings = get_settings().model_copy(update=update)
    client.app.dependency_overrides[get_settings] = lambda: settings


@pytest.mark.parametrize("code", [None, "", "wrong-code", "invite-cod"])
def test_signup_needs_the_invite_code_when_one_is_set(client: TestClient, code):
    use_settings(client, registration_invite_code=SecretStr("invite-code"))

    refused = client.post(
        "/auth/register", json={"email": EMAIL, "password": PASSWORD, "invite_code": code}
    )

    # One answer for a missing and a wrong code.
    assert refused.status_code == 403
    assert refused.json() == {"detail": "A valid invite code is needed"}


def test_signup_with_the_right_invite_code_works(client: TestClient):
    use_settings(client, registration_invite_code=SecretStr("invite-code"))

    created = client.post(
        "/auth/register",
        json={"email": EMAIL, "password": PASSWORD, "invite_code": "invite-code"},
    )

    assert created.status_code == 201
    assert login(client).status_code == 200


def test_the_global_signup_cap_refuses_extra_accounts(client: TestClient):
    use_settings(client, global_daily_signups=2)

    statuses = [register(client, email=f"user{i}@example.com").status_code for i in range(3)]

    assert statuses == [201, 201, 429]
    refused = register(client, email="late@example.com")
    assert 1 <= int(refused.headers["Retry-After"]) <= 24 * 3600
