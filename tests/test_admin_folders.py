"""Folder CRUD via the admin API."""

from __future__ import annotations

from tests.conftest import (
    CONFIG,
    create_folder,
    parse_folder_id_from_location,
)


def test_create_folder_then_list_on_dashboard(admin_client):
    fid = create_folder(admin_client, "My First Folder")

    resp = admin_client.get("/admin")
    assert resp.status_code == 200
    assert "My First Folder" in resp.text
    # Pretty slug visible on the dashboard
    assert "/my-first-folder" in resp.text
    # The newly created folder is reachable on its detail page
    detail = admin_client.get(f"/admin/folders/{fid}")
    assert detail.status_code == 200
    assert "My First Folder" in detail.text


def test_create_folder_with_duplicate_name_dedupes_slug(admin_client):
    fid1 = create_folder(admin_client, "Marketing")
    fid2 = create_folder(admin_client, "Marketing")
    assert fid1 != fid2
    dashboard = admin_client.get("/admin").text
    # Both folders rendered, with disambiguated slugs.
    assert "/marketing" in dashboard
    assert "/marketing-2" in dashboard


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
