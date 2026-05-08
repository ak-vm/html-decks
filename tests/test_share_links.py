"""Share-link CRUD: create / edit / rotate / delete; multi-link semantics.

The data model is: 1 folder -> N share links. Each link has its own
short uid, unguessable token, optional bcrypt-hashed password, and
optional purpose.
"""

from __future__ import annotations

from tests.conftest import (
    CONFIG,
    create_folder,
    create_share_link,
    list_share_links,
    link_db_ids,
    upload_deck,
)


def _new_folder_with_one_deck(admin_client):
    fid = create_folder(admin_client, "Multi-link demo")
    upload_deck(admin_client, fid, "deck", CONFIG.sample_html)
    return fid


# ---------- create ----------

def test_create_open_link(admin_client):
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid)
    links = list_share_links(admin_client, fid)
    assert len(links) == 1
    assert len(links[0]["token"]) >= 16  # truly opaque
    assert links[0]["uid"]


def test_create_multiple_links_with_different_purposes(admin_client):
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid, purpose="ACME demo")
    create_share_link(admin_client, fid, purpose="Beta Co demo")
    create_share_link(admin_client, fid, purpose="Internal review")

    page = admin_client.get(f"/admin/folders/{fid}").text
    assert "ACME demo" in page
    assert "Beta Co demo" in page
    assert "Internal review" in page

    links = list_share_links(admin_client, fid)
    assert len(links) == 3
    # All tokens distinct
    assert len({l["token"] for l in links}) == 3
    # All uids distinct
    assert len({l["uid"] for l in links}) == 3


def test_create_link_with_purpose_too_long_returns_inline_error(admin_client):
    fid = _new_folder_with_one_deck(admin_client)
    resp = admin_client.post(
        f"/admin/folders/{fid}/links",
        data={"purpose": "x" * 600},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].endswith("?error=purpose_too_long")


# ---------- edit ----------

def test_edit_link_changes_purpose(admin_client):
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid, purpose="old purpose")
    link_id = link_db_ids(admin_client, fid)[0]

    resp = admin_client.post(
        f"/admin/links/{link_id}/update",
        data={"purpose": "new purpose"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    page = admin_client.get(f"/admin/folders/{fid}").text
    assert "new purpose" in page
    assert "old purpose" not in page


def test_edit_link_can_add_password(admin_client, client):
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid)  # open
    link_id = link_db_ids(admin_client, fid)[0]
    token = list_share_links(admin_client, fid)[0]["token"]

    # Open initially.
    assert client.get(f"/s/{token}/").status_code == 200

    # Lock it down.
    resp = admin_client.post(
        f"/admin/links/{link_id}/update",
        data={"has_password": "on", "password": "secret-pwd"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # Now requires unlock.
    r = client.get(f"/s/{token}/", follow_redirects=False)
    assert r.status_code == 303
    assert "/unlock" in r.headers["location"]


def test_edit_link_can_remove_password(admin_client, client):
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid, has_password=True, password="initial-pwd")
    link_id = link_db_ids(admin_client, fid)[0]
    token = list_share_links(admin_client, fid)[0]["token"]

    # Strip password.
    resp = admin_client.post(
        f"/admin/links/{link_id}/update",
        data={"purpose": ""},   # has_password not sent => unchecked
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # No password gate now.
    assert client.get(f"/s/{token}/").status_code == 200


def test_edit_link_keeps_existing_password_when_password_field_blank(
    admin_client, client
):
    """If the admin re-submits the edit form with has_password ticked
    but the password field empty (and a password is already saved), we
    keep the saved password — never accidentally remove it or 500."""
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid, has_password=True, password="keep-me")
    link_id = link_db_ids(admin_client, fid)[0]
    token = list_share_links(admin_client, fid)[0]["token"]

    resp = admin_client.post(
        f"/admin/links/{link_id}/update",
        data={"has_password": "on", "purpose": "changed"},  # blank pwd
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "?error=" not in resp.headers["location"]

    # Old password still works.
    r_unlock = client.post(
        f"/s/{token}/unlock",
        data={"password": "keep-me"},
        follow_redirects=False,
    )
    assert r_unlock.status_code == 303
    assert client.get(f"/s/{token}/").status_code == 200


# ---------- rotate ----------

def test_rotate_link_changes_only_that_links_token(admin_client, client):
    fid = _new_folder_with_one_deck(admin_client)
    create_share_link(admin_client, fid)
    create_share_link(admin_client, fid)
    links_before = list_share_links(admin_client, fid)
    assert len(links_before) == 2
    db_ids = link_db_ids(admin_client, fid)

    # Rotate the second one (oldest is bottom; first DB id was first
    # created).
    rotate_id = db_ids[0]
    admin_client.post(f"/admin/links/{rotate_id}/rotate", follow_redirects=False)

    links_after = list_share_links(admin_client, fid)
    # One token changed; one stayed the same.
    before_tokens = {l["token"] for l in links_before}
    after_tokens = {l["token"] for l in links_after}
    assert len(before_tokens & after_tokens) == 1
    assert len(after_tokens - before_tokens) == 1


# ---------- delete ----------

def test_delete_link_returns_404_for_unknown(admin_client):
    resp = admin_client.post("/admin/links/99999/delete", follow_redirects=False)
    assert resp.status_code == 404


def test_unauth_cannot_create_link(client):
    resp = client.post("/admin/folders/1/links", data={}, follow_redirects=False)
    assert resp.status_code == 401
