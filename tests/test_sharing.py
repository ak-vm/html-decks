"""End-to-end share + view flow: create folder, upload deck, share with
optional password, and verify viewers can / cannot access."""

from __future__ import annotations

from tests.conftest import (
    CONFIG,
    create_folder,
    deck_slug_of,
    set_share,
    share_token_of,
    upload_deck,
)


def _setup_shared_folder(
    admin_client,
    *,
    name: str = "Public Folder",
    deck_name: str = "deck-1",
    password: str | None = None,
) -> tuple[int, str, str]:
    """Helper: create a folder, upload one deck, optionally set a password.

    Returns ``(folder_id, share_token, deck_slug)``.
    """
    fid = create_folder(admin_client, name)
    upload_deck(admin_client, fid, deck_name, CONFIG.sample_html)
    if password is not None:
        set_share(admin_client, fid, is_shared=True, has_password=True, password=password)
    else:
        set_share(admin_client, fid, is_shared=True)
    token = share_token_of(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, deck_name)
    return fid, token, slug


# ============================ business: no password ============================

def test_shared_folder_index_is_public(admin_client, client):
    _fid, token, _slug = _setup_shared_folder(admin_client, name="Open Decks")
    resp = client.get(f"/s/{token}/")
    assert resp.status_code == 200
    assert "Open Decks" in resp.text
    assert "deck-1" in resp.text


def test_shared_deck_renders_uploaded_html(admin_client, client):
    _fid, token, slug = _setup_shared_folder(admin_client)
    resp = client.get(f"/s/{token}/{slug}")
    assert resp.status_code == 200
    assert "<h1>Hello deck</h1>" in resp.text
    assert "text/html" in resp.headers.get("content-type", "")


def test_unknown_share_token_returns_404(client):
    resp = client.get("/s/clearly-not-a-real-token/")
    assert resp.status_code == 404


def test_unsharing_a_folder_invalidates_its_link(admin_client, client):
    fid, token, _slug = _setup_shared_folder(admin_client)
    # First it works
    assert client.get(f"/s/{token}/").status_code == 200

    # Then disable sharing
    set_share(admin_client, fid, is_shared=False)
    assert client.get(f"/s/{token}/").status_code == 404


def test_rotate_share_link_invalidates_old_token(admin_client, client):
    fid, old_token, _slug = _setup_shared_folder(admin_client)
    assert client.get(f"/s/{old_token}/").status_code == 200

    resp = admin_client.post(
        f"/admin/folders/{fid}/rotate-link", follow_redirects=False
    )
    assert resp.status_code == 303

    new_token = share_token_of(admin_client, fid)
    assert new_token != old_token
    assert client.get(f"/s/{old_token}/").status_code == 404
    assert client.get(f"/s/{new_token}/").status_code == 200


def test_rotate_link_when_not_shared_returns_400(admin_client):
    fid = create_folder(admin_client, "Not Shared")
    resp = admin_client.post(
        f"/admin/folders/{fid}/rotate-link", follow_redirects=False
    )
    assert resp.status_code == 400


# ============================ business: password gate ============================

def test_password_protected_folder_requires_unlock(admin_client, client):
    _fid, token, slug = _setup_shared_folder(
        admin_client, password=CONFIG.folder_password
    )
    # Plain GET on the folder index redirects to the unlock page
    resp = client.get(f"/s/{token}/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/unlock?next=/s/{token}/"

    # Same for an individual deck
    resp_deck = client.get(f"/s/{token}/{slug}", follow_redirects=False)
    assert resp_deck.status_code == 303
    assert resp_deck.headers["location"] == f"/s/{token}/unlock?next=/s/{token}/{slug}"


def test_correct_password_unlocks_and_persists(admin_client, client):
    _fid, token, slug = _setup_shared_folder(
        admin_client, password=CONFIG.folder_password
    )
    # Submit correct password
    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": CONFIG.folder_password, "next": f"/s/{token}/{slug}"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/{slug}"

    set_cookie = resp.headers.get("set-cookie", "")
    assert "hd_unlock=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "samesite=lax" in set_cookie.lower()
    # Unlock cookie is scoped to the share namespace, not the whole site.
    assert "Path=/s" in set_cookie

    # Subsequent requests on the same client session reuse the cookie.
    deck_resp = client.get(f"/s/{token}/{slug}")
    assert deck_resp.status_code == 200
    assert "<h1>Hello deck</h1>" in deck_resp.text

    # And the folder index is now reachable too
    idx_resp = client.get(f"/s/{token}/")
    assert idx_resp.status_code == 200


def test_wrong_password_returns_401_and_does_not_set_unlock_cookie(admin_client, client):
    _fid, token, _slug = _setup_shared_folder(
        admin_client, password=CONFIG.folder_password
    )
    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": "totally-wrong"},
        follow_redirects=False,
    )
    assert resp.status_code == 401
    assert "Incorrect password" in resp.text
    assert "set-cookie" not in {k.lower() for k in resp.headers.keys()} or \
        "hd_unlock=" not in resp.headers.get("set-cookie", "")


def test_unlock_form_renders_for_protected_folder(admin_client, client):
    _fid, token, _slug = _setup_shared_folder(
        admin_client, password=CONFIG.folder_password
    )
    resp = client.get(f"/s/{token}/unlock")
    assert resp.status_code == 200
    assert 'name="password"' in resp.text


def test_unlock_for_unprotected_folder_redirects_to_index(admin_client, client):
    """If the folder isn't password-protected, hitting /unlock should
    just send the user to the folder index — no form needed."""
    _fid, token, _slug = _setup_shared_folder(admin_client)  # no password
    resp = client.get(f"/s/{token}/unlock", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/"


def test_password_too_short_rejected(admin_client):
    fid = create_folder(admin_client, "WeakPass")
    resp = admin_client.post(
        f"/admin/folders/{fid}/share",
        data={
            "is_shared": "on",
            "has_password": "on",
            "password": CONFIG.weak_password,  # < 4 chars
        },
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_unsharing_clears_password_so_re_sharing_starts_open(admin_client, client):
    fid, token, _ = _setup_shared_folder(
        admin_client, password=CONFIG.folder_password
    )
    # Stop sharing
    set_share(admin_client, fid, is_shared=False)
    # Re-share (no password this time). New token issued.
    set_share(admin_client, fid, is_shared=True)
    new_token = share_token_of(admin_client, fid)
    assert new_token != token

    # The new link is open.
    resp = client.get(f"/s/{new_token}/")
    assert resp.status_code == 200


def test_changing_password_invalidates_old_unlock_cookie_on_rotate(admin_client, client):
    """Rotate the share link after the viewer has unlocked once. The
    new link's namespace is different (different token), so the old
    unlock cookie can't grant access to the new token."""
    fid, old_token, _slug = _setup_shared_folder(
        admin_client, password=CONFIG.folder_password
    )
    # Viewer unlocks the old token.
    r1 = client.post(
        f"/s/{old_token}/unlock",
        data={"password": CONFIG.folder_password},
        follow_redirects=False,
    )
    assert r1.status_code == 303

    # Admin rotates the link.
    admin_client.post(
        f"/admin/folders/{fid}/rotate-link", follow_redirects=False
    )
    new_token = share_token_of(admin_client, fid)

    # The new token still requires the password (the old unlock cookie
    # references the OLD token).
    r2 = client.get(f"/s/{new_token}/", follow_redirects=False)
    assert r2.status_code == 303
    assert r2.headers["location"].endswith(f"/s/{new_token}/unlock?next=/s/{new_token}/")
