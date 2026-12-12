"""Authentication, Argon2, JWT, refresh rotation, CSRF, and rate limiting tests."""

from fastapi.testclient import TestClient

from app.core.security import hash_password, verify_password


def _register_and_login(client: TestClient, email: str, password: str = "StrongPass123!") -> str:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Test User", "password": password},
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    csrf_token = login.json()["csrf_token"]
    assert client.cookies.get("documind_access_token")
    assert client.cookies.get("documind_refresh_token")
    return csrf_token


def test_argon2_password_hashing():
    hashed = hash_password("SuperSecretPass99!")
    assert hashed.startswith("$argon2id$")
    assert verify_password("SuperSecretPass99!", hashed) is True
    assert verify_password("WrongPass!", hashed) is False


def test_register_login_csrf_refresh_rotation_and_logout(client: TestClient):
    csrf = _register_and_login(client, "alice@example.com")

    # Protected GET works with HTTP-only cookie
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "alice@example.com"

    # Default workspace was provisioned on registration
    ws = client.get("/api/v1/workspaces")
    assert ws.status_code == 200
    assert ws.json()["total"] == 1

    # Cookie-authenticated unsafe POST without CSRF token must fail (403)
    no_csrf = client.post("/api/v1/workspaces", json={"name": "Blocked Workspace"})
    assert no_csrf.status_code == 403

    # With valid X-CSRF-Token it succeeds
    with_csrf = client.post(
        "/api/v1/workspaces",
        json={"name": "Research Workspace"},
        headers={"X-CSRF-Token": csrf},
    )
    assert with_csrf.status_code == 201

    # Refresh token rotation
    old_refresh = client.cookies.get("documind_refresh_token")
    ref = client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert ref.status_code == 200
    new_csrf = ref.json()["csrf_token"]
    new_refresh = client.cookies.get("documind_refresh_token")
    assert new_refresh and new_refresh != old_refresh

    # Reusing already-rotated refresh token must fail and revoke token family
    client.cookies.set("documind_refresh_token", old_refresh)
    reuse = client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": new_csrf})
    assert reuse.status_code == 401

    # Logout clears cookies
    out = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": new_csrf})
    assert out.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_login_rate_limiting(client: TestClient):
    client.post(
        "/api/v1/auth/register",
        json={"email": "ratelimit@example.com", "full_name": "RL User", "password": "ValidPassword123!"},
    )
    for _ in range(10):
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "ratelimit@example.com", "password": "WrongPassword!"},
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "ratelimit@example.com", "password": "WrongPassword!"},
    )
    assert blocked.status_code == 429
