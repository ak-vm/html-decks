"""Folder CRUD via the admin API.

Covers the new model: a folder has a UID + optional purpose +
created_at, and folder NAMES are NOT unique (two folders called
"Marketing" can coexist; the UID disambiguates).
"""

from __future__ import annotations

import re

from tests.conftest import (
    create_folder,
    parse_folder_id_from_location,
)

UID_PATTERN = re.compile(r"<code>([A-Za-z0-9_\-]{4,16})</code>")


# ---------------------------- happy paths ----------------------------

def test_create_folder_then_list_on_dashboard(admin_client):
    fid = create_folder(admin_client, "My First Folder")

    resp = admin_client.get("/admin")
    assert resp.status_code == 200
    assert "My First Folder" in resp.text

    detail = admin_client.get(f"/admin/folders/{fid}")
    assert detail.status_code == 200
    assert "My First Folder" in detail.text
    # The detail page surfaces the folder UID
    assert "UID:" in detail.text


def test_dashboard_shows_uid_and_created_at_for_new_folder(admin_client):
    create_folder(admin_client, "Has Metadata")
    page = admin_client.get("/admin").text
    # UID column is present
    assert UID_PATTERN.search(page) is not None
    # Created (UTC) column shows a date-like timestamp
    # (yyyy-mm-dd HH:MM)
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", page)


def test_create_folder_with_purpose_displays_it(admin_client):
    create_folder(admin_client, "Marketing", purpose="ACME pitch deck")
    page = admin_client.get("/admin").text
    assert "ACME pitch deck" in page


def test_purpose_is_optional(admin_client):
    fid = create_folder(admin_client, "No Purpose")
    detail = admin_client.get(f"/admin/folders/{fid}")
    assert detail.status_code == 200


def test_can_create_multiple_folders_with_same_name(admin_client):
    """Enhancement 1: name uniqueness was dropped, UID disambiguates."""
    fid1 = create_folder(admin_client, "Marketing", purpose="for ACME")
    fid2 = create_folder(admin_client, "Marketing", purpose="for Beta Co")
    assert fid1 != fid2

    dash = admin_client.get("/admin").text
    # Two distinct rows, both "Marketing"
    assert dash.count("<strong>Marketing</strong>") == 2
    # Both purposes are visible
    assert "for ACME" in dash
    assert "for Beta Co" in dash

    # The two folders have DIFFERENT uids
    uids = UID_PATTERN.findall(dash)
    assert len(uids) >= 2
    assert len(set(uids)) == len(uids)


def test_update_folder_name_and_purpose(admin_client):
    fid = create_folder(admin_client, "Original Name", purpose="original")
    resp = admin_client.post(
        f"/admin/folders/{fid}/update",
        data={"name": "Renamed", "purpose": "updated"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    detail = admin_client.get(f"/admin/folders/{fid}").text
    assert "Renamed" in detail
    assert "updated" in detail


def test_clearing_purpose_works(admin_client):
    fid = create_folder(admin_client, "Clear Purpose", purpose="will be cleared")
    resp = admin_client.post(
        f"/admin/folders/{fid}/update",
        data={"name": "Clear Purpose", "purpose": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    detail = admin_client.get(f"/admin/folders/{fid}").text
    assert "will be cleared" not in detail


# ----------------------------- edge cases -----------------------------

def test_create_folder_with_empty_name_returns_400(admin_client):
    resp = admin_client.post(
        "/admin/folders", data={"name": "   "}, follow_redirects=False
    )
    assert resp.status_code == 400


def test_create_folder_with_excessive_name_returns_400(admin_client):
    resp = admin_client.post(
        "/admin/folders", data={"name": "a" * 1000}, follow_redirects=False
    )
    assert resp.status_code == 400


def test_create_folder_with_excessive_purpose_returns_400(admin_client):
    resp = admin_client.post(
        "/admin/folders",
        data={"name": "OK", "purpose": "p" * 5000},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_delete_folder_removes_it_from_dashboard(admin_client):
    fid = create_folder(admin_client, "Throwaway")
    resp = admin_client.post(
        f"/admin/folders/{fid}/delete", follow_redirects=False
    )
    assert resp.status_code == 303

    dashboard = admin_client.get("/admin").text
    assert "Throwaway" not in dashboard


def test_delete_unknown_folder_returns_404(admin_client):
    resp = admin_client.post(
        "/admin/folders/99999/delete", follow_redirects=False
    )
    assert resp.status_code == 404


def test_unknown_folder_detail_returns_404(admin_client):
    resp = admin_client.get("/admin/folders/99999")
    assert resp.status_code == 404


def test_create_folder_redirect_target_matches_detail_page(admin_client):
    resp = admin_client.post(
        "/admin/folders", data={"name": "Redirect Check"}, follow_redirects=False
    )
    assert resp.status_code == 303
    fid = parse_folder_id_from_location(resp.headers["location"])
    assert resp.headers["location"] == f"/admin/folders/{fid}"
