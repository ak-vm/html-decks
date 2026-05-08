"""End-to-end share + view flow.

Sharing model
-------------
Each folder has its own list of share links. Each share link has its
own token, optional password, and optional purpose. Deleting one link
does not affect siblings.
"""

from __future__ import annotations

from tests.conftest import (
    CONFIG,
    create_folder,
    create_share_link,
    deck_slug_of,
    first_share_token,
    link_db_ids,
    list_share_links,
    share_folder,
    upload_deck,
)


def _seed_folder_with_deck(
    admin_client,
    *,
    name: str = "Public Folder",
    deck_name: str = "deck-1",
) -> tuple[int, str]:
    fid = create_folder(admin_client, name)
    upload_deck(admin_client, fid, deck_name, CONFIG.sample_html)
    return fid, deck_name


# ============================ business: open share ============================

def test_shared_folder_index_is_public(admin_client, client):
    fid, _ = _seed_folder_with_deck(admin_client, name="Open Decks")
    token = share_folder(admin_client, fid)

    resp = client.get(f"/s/{token}/")
    assert resp.status_code == 200
    assert "Open Decks" in resp.text
    assert "deck-1" in resp.text


def test_shared_deck_renders_uploaded_html(admin_client, client):
    fid, deck_name = _seed_folder_with_deck(admin_client)
    token = share_folder(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, deck_name)

    resp = client.get(f"/s/{token}/{slug}")
    assert resp.status_code == 200
    assert "<h1>Hello deck</h1>" in resp.text
    assert "text/html" in resp.headers.get("content-type", "")


def test_unknown_share_token_returns_404(client):
    resp = client.get("/s/clearly-not-a-real-token/")
    assert resp.status_code == 404


def test_deleting_one_link_does_not_affect_others(admin_client, client):
    """The big enhancement: 1 folder -> N links. Revoke one, others
    keep working."""
    fid, _ = _seed_folder_with_deck(admin_client)
    create_share_link(admin_client, fid)            # link A (no pwd)
    create_share_link(admin_client, fid, purpose="for ACME")  # link B
    links = list_share_links(admin_client, fid)
    assert len(links) == 2
    token_a, token_b = links[0]["token"], links[1]["token"]
    assert token_a != token_b

    # Both work.
    assert client.get(f"/s/{token_a}/").status_code == 200
    assert client.get(f"/s/{token_b}/").status_code == 200

    # Delete link A (find its DB id).
    db_ids = link_db_ids(admin_client, fid)
    assert len(db_ids) == 2
    # Delete the link whose token matches token_a (newest is shown
    # first; we don't care which is which, just ensure exactly one is
    # killed).
    resp = admin_client.post(
        f"/admin/links/{db_ids[-1]}/delete", follow_redirects=False
    )
    assert resp.status_code == 303

    remaining = list_share_links(admin_client, fid)
    assert len(remaining) == 1
    surviving_token = remaining[0]["token"]
    assert client.get(f"/s/{surviving_token}/").status_code == 200
    # The deleted token 404s.
    deleted_token = token_a if surviving_token == token_b else token_b
    assert client.get(f"/s/{deleted_token}/").status_code == 404


def test_rotate_share_link_invalidates_old_token(admin_client, client):
    fid, _ = _seed_folder_with_deck(admin_client)
    old_token = share_folder(admin_client, fid)
    assert client.get(f"/s/{old_token}/").status_code == 200

    link_id = link_db_ids(admin_client, fid)[0]
    resp = admin_client.post(
        f"/admin/links/{link_id}/rotate", follow_redirects=False
    )
    assert resp.status_code == 303

    new_token = first_share_token(admin_client, fid)
    assert new_token != old_token
    assert client.get(f"/s/{old_token}/").status_code == 404
    assert client.get(f"/s/{new_token}/").status_code == 200


def test_dashboard_shows_link_count_not_a_single_url(admin_client):
    """The user explicitly asked: dashboard shows the COUNT of links
    per folder, not the URL."""
    fid, _ = _seed_folder_with_deck(admin_client, name="Counted")
    create_share_link(admin_client, fid)
    create_share_link(admin_client, fid)
    create_share_link(admin_client, fid)

    dash = admin_client.get("/admin").text
    # Three links visible as a count
    assert "3 link" in dash
    # And the dashboard does NOT leak the public token directly
    tokens = [l["token"] for l in list_share_links(admin_client, fid)]
    for tok in tokens:
        assert f"/s/{tok}/" not in dash, "dashboard should not expose the public URL"


def test_share_links_table_shows_uid_and_created_at(admin_client):
    """Per-link UID and created_at must be visible on the folder
    detail page."""
    fid, _ = _seed_folder_with_deck(admin_client)
    create_share_link(admin_client, fid, purpose="customer-x")
    page = admin_client.get(f"/admin/folders/{fid}").text
    # purpose visible
    assert "customer-x" in page
    # at least one link uid
    links = list_share_links(admin_client, fid)
    assert len(links) == 1
    assert f"<code>{links[0]['uid']}</code>" in page


# ============================ business: password gate ============================

def test_password_protected_link_requires_unlock(admin_client, client):
    fid, deck_name = _seed_folder_with_deck(admin_client)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)
    slug = deck_slug_of(admin_client, fid, deck_name)

    resp = client.get(f"/s/{token}/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/unlock?next=/s/{token}/"

    resp_deck = client.get(f"/s/{token}/{slug}", follow_redirects=False)
    assert resp_deck.status_code == 303
    assert resp_deck.headers["location"] == f"/s/{token}/unlock?next=/s/{token}/{slug}"


def test_correct_password_unlocks_and_persists(admin_client, client):
    fid, deck_name = _seed_folder_with_deck(admin_client)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)
    slug = deck_slug_of(admin_client, fid, deck_name)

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
    assert "Path=/s" in set_cookie

    deck_resp = client.get(f"/s/{token}/{slug}")
    assert deck_resp.status_code == 200
    assert "<h1>Hello deck</h1>" in deck_resp.text

    idx_resp = client.get(f"/s/{token}/")
    assert idx_resp.status_code == 200


def test_wrong_password_returns_401_and_does_not_set_unlock_cookie(admin_client, client):
    fid, _ = _seed_folder_with_deck(admin_client)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)
    resp = client.post(
        f"/s/{token}/unlock",
        data={"password": "totally-wrong"},
        follow_redirects=False,
    )
    assert resp.status_code == 401
    assert "Incorrect password" in resp.text
    set_cookie = resp.headers.get("set-cookie", "")
    assert "hd_unlock=" not in set_cookie


def test_unlock_form_renders_for_protected_link(admin_client, client):
    fid, _ = _seed_folder_with_deck(admin_client)
    token = share_folder(admin_client, fid, password=CONFIG.folder_password)
    resp = client.get(f"/s/{token}/unlock")
    assert resp.status_code == 200
    assert 'name="password"' in resp.text


def test_unlock_for_unprotected_link_redirects_to_index(admin_client, client):
    fid, _ = _seed_folder_with_deck(admin_client)
    token = share_folder(admin_client, fid)
    resp = client.get(f"/s/{token}/unlock", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/s/{token}/"


def test_unlock_cookie_is_link_scoped(admin_client, client):
    """A viewer who unlocked link A must NOT thereby unlock link B,
    even on the same folder. Each share_token gets its own gate."""
    fid, _ = _seed_folder_with_deck(admin_client)
    # Create links with passwords; we'll match tokens to passwords by
    # trying each password against the unlock endpoint. This avoids
    # depending on the (newest-first) display order of the listing.
    create_share_link(admin_client, fid, has_password=True, password="alpha-secret")
    create_share_link(admin_client, fid, has_password=True, password="beta-secret")
    links = list_share_links(admin_client, fid)
    assert len(links) == 2

    # Probe to figure out which token has which password.
    def _probe(token: str, pwd: str) -> bool:
        from fastapi.testclient import TestClient
        from app.main import app as _app
        with TestClient(_app, base_url=CONFIG.base_url) as probe:
            r = probe.post(
                f"/s/{token}/unlock", data={"password": pwd}, follow_redirects=False,
            )
            return r.status_code == 303

    token_a = next(l["token"] for l in links if _probe(l["token"], "alpha-secret"))
    token_b = next(l["token"] for l in links if l["token"] != token_a)

    # Viewer unlocks A with its password (using the test's main client)
    r1 = client.post(
        f"/s/{token_a}/unlock",
        data={"password": "alpha-secret"},
        follow_redirects=False,
    )
    assert r1.status_code == 303
    # A now opens for them
    assert client.get(f"/s/{token_a}/").status_code == 200
    # But B does NOT.
    r2 = client.get(f"/s/{token_b}/", follow_redirects=False)
    assert r2.status_code == 303
    assert r2.headers["location"].endswith(f"/s/{token_b}/unlock?next=/s/{token_b}/")


def test_independent_passwords_per_link(admin_client, client):
    fid, _ = _seed_folder_with_deck(admin_client)
    create_share_link(admin_client, fid, has_password=True, password="alpha-secret")
    create_share_link(admin_client, fid, has_password=True, password="beta-secret")
    links = list_share_links(admin_client, fid)

    # Find which token corresponds to which password by probing
    # (independent of the display ordering).
    from fastapi.testclient import TestClient
    from app.main import app as _app

    def _probe(token: str, pwd: str) -> bool:
        with TestClient(_app, base_url=CONFIG.base_url) as probe:
            r = probe.post(
                f"/s/{token}/unlock", data={"password": pwd}, follow_redirects=False,
            )
            return r.status_code == 303

    token_a = next(l["token"] for l in links if _probe(l["token"], "alpha-secret"))
    token_b = next(l["token"] for l in links if l["token"] != token_a)

    # Wrong password for B (alpha pwd shouldn't open B).
    resp = client.post(
        f"/s/{token_b}/unlock",
        data={"password": "alpha-secret"},
        follow_redirects=False,
    )
    assert resp.status_code == 401

    # Right password for B opens B.
    resp = client.post(
        f"/s/{token_b}/unlock",
        data={"password": "beta-secret"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # Same client now also opens A with A's pwd (independent unlocks).
    resp = client.post(
        f"/s/{token_a}/unlock",
        data={"password": "alpha-secret"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert client.get(f"/s/{token_a}/").status_code == 200
    assert client.get(f"/s/{token_b}/").status_code == 200
