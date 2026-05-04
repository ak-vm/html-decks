"""Deck upload / replace / rename / delete via the admin API + edge cases."""

from __future__ import annotations

from tests.conftest import (
    CONFIG,
    create_folder,
    deck_slug_of,
    set_share,
    share_token_of,
    upload_deck,
)


# ----------------------------- happy paths -----------------------------

def test_upload_deck_into_folder(admin_client):
    fid = create_folder(admin_client, "Sales")
    upload_deck(admin_client, fid, CONFIG.sample_deck_name, CONFIG.sample_html)

    page = admin_client.get(f"/admin/folders/{fid}")
    assert page.status_code == 200
    assert CONFIG.sample_deck_name in page.text
    # The deck page shows a size in KB
    assert "KB" in page.text


def test_replace_deck_changes_what_viewers_get(admin_client, client):
    fid = create_folder(admin_client, "Replaceable")
    upload_deck(admin_client, fid, "deck-a", CONFIG.sample_html)

    # Make it shareable so we can actually fetch the deck via public API.
    set_share(admin_client, fid, is_shared=True)
    token = share_token_of(admin_client, fid)
    slug = deck_slug_of(admin_client, fid, "deck-a")

    # Find deck id from rename form action — but easier: replace via the
    # admin POST endpoint which keys off id. We need the deck id.
    # Read the folder page and find the replace form action.
    page = admin_client.get(f"/admin/folders/{fid}").text
    import re
    m = re.search(r"/admin/decks/(\d+)/replace", page)
    assert m, "could not find deck id on folder page"
    deck_id = int(m.group(1))

    # Sanity: the original content is served.
    public = client.get(f"/s/{token}/{slug}")
    assert public.status_code == 200
    assert "Hello deck" in public.text

    # Replace the file.
    resp = admin_client.post(
        f"/admin/decks/{deck_id}/replace",
        files={"file": ("new.html", CONFIG.replacement_html, "text/html")},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    public2 = client.get(f"/s/{token}/{slug}")
    assert public2.status_code == 200
    assert "Replacement" in public2.text
    assert "Hello deck" not in public2.text


def test_rename_deck_changes_displayed_name(admin_client):
    fid = create_folder(admin_client, "Renames")
    upload_deck(admin_client, fid, "old-name", CONFIG.sample_html)

    page = admin_client.get(f"/admin/folders/{fid}").text
    import re
    m = re.search(r"/admin/decks/(\d+)/rename", page)
    assert m
    deck_id = int(m.group(1))

    resp = admin_client.post(
        f"/admin/decks/{deck_id}/rename",
        data={"name": "Brand New Name"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    page2 = admin_client.get(f"/admin/folders/{fid}").text
    assert "Brand New Name" in page2
    # Slug stays the same (URL stability for already-shared links)
    assert "old-name" in page2 or "<code>old-name</code>" in page2


def test_delete_deck_removes_it_from_folder(admin_client):
    fid = create_folder(admin_client, "Cleanup")
    upload_deck(admin_client, fid, "to-delete", CONFIG.sample_html)

    page = admin_client.get(f"/admin/folders/{fid}").text
    import re
    m = re.search(r"/admin/decks/(\d+)/delete", page)
    assert m
    deck_id = int(m.group(1))

    resp = admin_client.post(
        f"/admin/decks/{deck_id}/delete", follow_redirects=False
    )
    assert resp.status_code == 303

    after = admin_client.get(f"/admin/folders/{fid}").text
    assert "to-delete" not in after


def test_deleting_folder_also_drops_its_decks(admin_client, client):
    """The folder-delete endpoint should remove decks (and their files)
    so subsequent share access 404s."""
    fid = create_folder(admin_client, "Bye Folder")
    upload_deck(admin_client, fid, "doomed", CONFIG.sample_html)
    set_share(admin_client, fid, is_shared=True)
    token = share_token_of(admin_client, fid)

    # Verify it works first
    assert client.get(f"/s/{token}/").status_code == 200

    # Now nuke the folder
    resp = admin_client.post(
        f"/admin/folders/{fid}/delete", follow_redirects=False
    )
    assert resp.status_code == 303

    # Public link must 404 now
    assert client.get(f"/s/{token}/").status_code == 404


# ----------------------------- edge cases -----------------------------

def test_upload_non_html_extension_rejected(admin_client):
    fid = create_folder(admin_client, "Strict")
    resp = admin_client.post(
        f"/admin/folders/{fid}/decks",
        data={"name": "evil"},
        files={"file": ("evil.exe", b"MZ\x00\x00\x00", "application/octet-stream")},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_upload_disallowed_content_type_rejected(admin_client):
    fid = create_folder(admin_client, "Strict CT")
    resp = admin_client.post(
        f"/admin/folders/{fid}/decks",
        data={"name": "ct"},
        files={"file": ("page.html", b"<html></html>", "image/png")},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_upload_too_large_returns_413(admin_client):
    """MAX_UPLOAD_MB=1 in tests; payload is ~2 MB."""
    fid = create_folder(admin_client, "Big")
    resp = admin_client.post(
        f"/admin/folders/{fid}/decks",
        data={"name": "huge"},
        files={"file": ("huge.html", CONFIG.over_limit_blob, "text/html")},
        follow_redirects=False,
    )
    assert resp.status_code == 413


def test_upload_empty_name_rejected(admin_client):
    fid = create_folder(admin_client, "No Name")
    resp = admin_client.post(
        f"/admin/folders/{fid}/decks",
        data={"name": "  "},
        files={"file": ("x.html", b"<html></html>", "text/html")},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_upload_to_unknown_folder_returns_404(admin_client):
    resp = admin_client.post(
        "/admin/folders/99999/decks",
        data={"name": "ghost"},
        files={"file": ("x.html", b"<html></html>", "text/html")},
        follow_redirects=False,
    )
    assert resp.status_code == 404


def test_two_decks_same_name_get_unique_slugs(admin_client):
    fid = create_folder(admin_client, "Dups")
    upload_deck(admin_client, fid, "Same Name", CONFIG.sample_html)
    upload_deck(admin_client, fid, "Same Name", CONFIG.replacement_html)

    page = admin_client.get(f"/admin/folders/{fid}").text
    # Two distinct slugs visible
    assert "<code>same-name</code>" in page
    assert "<code>same-name-2</code>" in page
