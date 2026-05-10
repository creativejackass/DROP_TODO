import os
import re
import shutil
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

os.environ["APP_SECRET"] = "test-secret-change-me-long-enough"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="drop-todo-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(os.environ['DATA_DIR']) / 'test.db'}"
os.environ["BASE_URL"] = "http://testserver"
os.environ["MAX_UPLOAD_BYTES"] = "64"
os.environ["CHUNK_BYTES"] = "4"
os.environ["TRUSTED_HOSTS"] = "testserver,localhost"

from fastapi.testclient import TestClient

import app as app_module


def csrf_from_form(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, html
    return match.group(1)


def csrf_from_upload(html: str) -> str:
    match = re.search(r'data-csrf="([^"]+)"', html)
    assert match, html
    return match.group(1)


def reset_state() -> None:
    app_module.login_limiter.events.clear()
    app_module.unlock_limiter.events.clear()
    app_module.upload_init_limiter.events.clear()
    app_module.Base.metadata.drop_all(bind=app_module.engine)
    app_module.Base.metadata.create_all(bind=app_module.engine)
    shutil.rmtree(app_module.settings.transfers_dir, ignore_errors=True)
    shutil.rmtree(app_module.settings.partials_dir, ignore_errors=True)
    app_module.settings.ensure_dirs()
    with app_module.SessionLocal() as db:
        db.add(app_module.User(username="admin", password_hash=app_module.password_hasher.hash("password1234")))
        db.commit()


def login(client: TestClient) -> None:
    response = client.get("/login")
    token = csrf_from_form(response.text)
    response = client.post(
        "/login",
        data={"username": "admin", "password": "password1234", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303


def upload_csrf(client: TestClient) -> str:
    response = client.get("/")
    assert response.status_code == 200
    return csrf_from_upload(response.text)


def start_upload(client: TestClient, name: str, content: bytes, password: str = "", path: str | None = None) -> dict:
    token = upload_csrf(client)
    file_spec = {"name": name, "size": len(content)}
    if path:
        file_spec["path"] = path
    response = client.post(
        "/api/uploads/init",
        headers={"x-csrf-token": token},
        json={"files": [file_spec], "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()


def start_upload_many(client: TestClient, files: list[dict], password: str = "") -> dict:
    token = upload_csrf(client)
    response = client.post(
        "/api/uploads/init",
        headers={"x-csrf-token": token},
        json={"files": files, "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()


def upload_content(client: TestClient, transfer: dict, content: bytes) -> None:
    server_file = transfer["files"][0]
    secret = transfer["upload_secret"]
    chunk_size = server_file["chunk_size"]
    for index in range(server_file["total_chunks"]):
        start = index * chunk_size
        chunk = content[start : start + chunk_size]
        response = client.put(
            f"/api/uploads/{transfer['upload_id']}/files/{server_file['file_id']}/chunks/{index}",
            headers={"x-upload-secret": secret},
            content=chunk,
        )
        assert response.status_code == 200, response.text
    token = upload_csrf(client)
    response = client.post(
        f"/api/uploads/{transfer['upload_id']}/complete",
        headers={"x-csrf-token": token, "x-upload-secret": secret},
    )
    assert response.status_code == 200, response.text


def upload_many_content(client: TestClient, transfer: dict, contents: dict[str, bytes]) -> None:
    secret = transfer["upload_secret"]
    for server_file in transfer["files"]:
        content = contents[server_file["path"]]
        chunk_size = server_file["chunk_size"]
        for index in range(server_file["total_chunks"]):
            start = index * chunk_size
            chunk = content[start : start + chunk_size]
            response = client.put(
                f"/api/uploads/{transfer['upload_id']}/files/{server_file['file_id']}/chunks/{index}",
                headers={"x-upload-secret": secret},
                content=chunk,
            )
            assert response.status_code == 200, response.text
    token = upload_csrf(client)
    response = client.post(
        f"/api/uploads/{transfer['upload_id']}/complete",
        headers={"x-csrf-token": token, "x-upload-secret": secret},
    )
    assert response.status_code == 200, response.text


def test_admin_login_csrf_and_rate_limit():
    reset_state()
    with TestClient(app_module.app) as client:
        response = client.post("/login", data={"username": "admin", "password": "password1234", "csrf_token": "bad"})
        assert response.status_code == 403

        response = client.get("/login")
        token = csrf_from_form(response.text)
        for _ in range(6):
            response = client.post("/login", data={"username": "admin", "password": "wrong", "csrf_token": token})
            assert response.status_code == 200
        response = client.post("/login", data={"username": "admin", "password": "wrong", "csrf_token": token})
        assert response.status_code == 429
        assert "retry-after" in response.headers


def test_admin_login_success_resets_failed_attempt_count():
    reset_state()
    with TestClient(app_module.app) as client:
        response = client.get("/login")
        token = csrf_from_form(response.text)
        for _ in range(5):
            response = client.post("/login", data={"username": "admin", "password": "wrong", "csrf_token": token})
            assert response.status_code == 200
        response = client.post(
            "/login",
            data={"username": "admin", "password": "password1234", "csrf_token": token},
            follow_redirects=False,
        )
        assert response.status_code == 303

        response = client.get("/login")
        token = csrf_from_form(response.text)
        response = client.post("/login", data={"username": "admin", "password": "wrong", "csrf_token": token})
        assert response.status_code == 200


def test_invite_upload_allowed_and_revoked_blocked():
    reset_state()
    with app_module.SessionLocal() as db:
        raw = app_module.create_invite(db, "tester", expires_days=1, max_uses=None)
        revoked = app_module.create_invite(db, "revoked", expires_days=1, max_uses=None)
        invite = app_module.valid_invite(db, revoked)
        invite.revoked_at = app_module.utcnow()
        db.commit()

    with TestClient(app_module.app) as client:
        page = client.get(f"/?invite={raw}")
        assert page.status_code == 200
        token = csrf_from_upload(page.text)
        response = client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"invite_token": raw, "files": [{"name": "a.txt", "size": 5}]},
        )
        assert response.status_code == 200, response.text

        page = client.get("/login")
        assert page.status_code == 200
        token = csrf_from_form(page.text)
        response = client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"invite_token": revoked, "files": [{"name": "b.txt", "size": 5}]},
        )
        assert response.status_code == 403


def test_public_mode_admin_toggle_allows_anonymous_upload():
    reset_state()
    with TestClient(app_module.app) as client:
        page = client.get("/login")
        token = csrf_from_form(page.text)
        response = client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"files": [{"name": "public.txt", "size": 5}]},
        )
        assert response.status_code == 403

        login(client)
        admin = client.get("/admin")
        token = csrf_from_form(admin.text)
        response = client.post(
            "/admin/settings/public-mode",
            data={"csrf_token": token, "public_uploads": "on"},
            follow_redirects=False,
        )
        assert response.status_code == 303

    with TestClient(app_module.app) as public_client:
        page = public_client.get("/")
        assert page.status_code == 200
        token = csrf_from_upload(page.text)
        response = public_client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"files": [{"name": "public.txt", "size": 5}]},
        )
        assert response.status_code == 200, response.text
        assert "share_url" in response.json()


def test_upload_init_accepts_large_photo_folder_file_count():
    reset_state()
    original_limit = app_module.settings.max_upload_bytes
    app_module.settings.max_upload_bytes = 512
    try:
        with TestClient(app_module.app) as client:
            login(client)
            token = upload_csrf(client)
            files = [
                {"name": f"photo-{index}.jpg", "path": f"album/photo-{index}.jpg", "size": 1}
                for index in range(150)
            ]
            response = client.post("/api/uploads/init", headers={"x-csrf-token": token}, json={"files": files})
            assert response.status_code == 200, response.text
            body = response.json()
            assert len(body["files"]) == 150
            assert body["files"][0]["path"] == "album/photo-0.jpg"
    finally:
        app_module.settings.max_upload_bytes = original_limit


def test_admin_public_url_setting_controls_generated_links():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        admin = client.get("/admin")
        token = csrf_from_form(admin.text)
        response = client.post(
            "/admin/settings/site",
            data={"csrf_token": token, "public_url": "https://files.example.com/"},
            follow_redirects=False,
        )
        assert response.status_code == 303

        transfer = start_upload(client, "domain.txt", b"abc")
        assert transfer["share_url"].startswith("https://files.example.com/s/")

        admin = client.get("/admin")
        token = csrf_from_form(admin.text)
        response = client.post(
            "/admin/invites",
            data={"csrf_token": token, "label": "domain", "expires_days": "1", "max_uses": ""},
            follow_redirects=True,
        )
        assert "https://files.example.com/?invite=" in response.text


def test_admin_shows_share_links_and_legacy_suffix_fallback():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload(client, "linked.txt", b"abc")
        with app_module.SessionLocal() as db:
            saved = db.query(app_module.Transfer).filter(
                app_module.Transfer.share_token_hash == app_module.hash_token(transfer["share_token"])
            ).first()
            assert saved.share_token == transfer["share_token"]
            legacy = app_module.Transfer(
                upload_id=app_module.make_token(18),
                upload_secret_hash=app_module.hash_token(app_module.make_token(32)),
                share_token_hash=app_module.hash_token(app_module.make_token(32)),
                share_token_suffix="legacy1",
                status="ready",
                total_size=0,
                expires_at=app_module.utcnow() + app_module.timedelta(days=1),
            )
            db.add(legacy)
            db.commit()

        admin = client.get("/admin")
        assert transfer["share_url"] in admin.text
        assert "Full link unavailable for older transfer" in admin.text
        assert "...legacy1" in admin.text


def test_admin_bulk_delete_transfers_requires_csrf_and_ignores_invalid_ids():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        first = start_upload(client, "one.txt", b"one")
        second = start_upload(client, "two.txt", b"two")
        upload_content(client, first, b"one")
        upload_content(client, second, b"two")
        with app_module.SessionLocal() as db:
            first_row = db.query(app_module.Transfer).filter(
                app_module.Transfer.share_token_hash == app_module.hash_token(first["share_token"])
            ).first()
            second_row = db.query(app_module.Transfer).filter(
                app_module.Transfer.share_token_hash == app_module.hash_token(second["share_token"])
            ).first()

        bad = client.post(
            "/admin/transfers/delete",
            data={"csrf_token": "bad", "transfer_ids": [str(first_row.id)]},
        )
        assert bad.status_code == 403

        admin = client.get("/admin")
        token = csrf_from_form(admin.text)
        response = client.post(
            "/admin/transfers/delete",
            data={"csrf_token": token, "transfer_ids": [str(first_row.id), str(second_row.id), "999999"]},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "Deleted 2 transfers" in response.text
        response = client.get(f"/s/{first['share_token']}")
        assert response.status_code == 200
        assert "Link doesn&#39;t exist or has expired." in response.text
        response = client.get(f"/s/{second['share_token']}")
        assert response.status_code == 200
        assert "Link doesn&#39;t exist or has expired." in response.text


def test_admin_clear_transfer_history_purges_only_inactive_transfers():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        active = start_upload(client, "active.txt", b"active")
        deleted = start_upload(client, "deleted.txt", b"deleted")
        expired = start_upload(client, "expired.txt", b"expired")
        upload_content(client, active, b"active")
        upload_content(client, deleted, b"deleted")
        upload_content(client, expired, b"expired")

        with app_module.SessionLocal() as db:
            deleted_row = db.query(app_module.Transfer).filter(
                app_module.Transfer.share_token_hash == app_module.hash_token(deleted["share_token"])
            ).first()
            expired_row = db.query(app_module.Transfer).filter(
                app_module.Transfer.share_token_hash == app_module.hash_token(expired["share_token"])
            ).first()
            deleted_row.status = "deleted"
            expired_row.expires_at = app_module.utcnow() - app_module.timedelta(days=1)
            db.commit()

        admin = client.get("/admin")
        token = csrf_from_form(admin.text)
        bad = client.post("/admin/transfers/clear-history", data={"csrf_token": "bad"})
        assert bad.status_code == 403
        response = client.post(
            "/admin/transfers/clear-history",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "Cleared 2 transfer history items" in response.text
        assert client.get(f"/s/{active['share_token']}").status_code == 200
        response = client.get(f"/s/{deleted['share_token']}")
        assert response.status_code == 200
        assert "Link doesn&#39;t exist or has expired." in response.text
        response = client.get(f"/s/{expired['share_token']}")
        assert response.status_code == 200
        assert "Link doesn&#39;t exist or has expired." in response.text


def test_chunk_upload_duplicate_complete_download_and_range():
    reset_state()
    content = b"hello world"
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload(client, "hello.txt", content)
        file_id = transfer["files"][0]["file_id"]
        upload_id = transfer["upload_id"]
        secret = transfer["upload_secret"]

        first = content[:4]
        response = client.put(
            f"/api/uploads/{upload_id}/files/{file_id}/chunks/0",
            headers={"x-upload-secret": secret},
            content=first,
        )
        assert response.status_code == 200
        response = client.put(
            f"/api/uploads/{upload_id}/files/{file_id}/chunks/0",
            headers={"x-upload-secret": secret},
            content=first,
        )
        assert response.status_code == 200
        assert response.json()["duplicate"] is True

        for index, chunk in enumerate([content[4:8], content[8:]], start=1):
            response = client.put(
                f"/api/uploads/{upload_id}/files/{file_id}/chunks/{index}",
                headers={"x-upload-secret": secret},
                content=chunk,
            )
            assert response.status_code == 200
        token = upload_csrf(client)
        response = client.post(
            f"/api/uploads/{upload_id}/complete",
            headers={"x-csrf-token": token, "x-upload-secret": secret},
        )
        assert response.status_code == 200

        response = client.get(f"/s/{transfer['share_token']}/download/{file_id}")
        assert response.status_code == 200
        assert response.content == content
        assert "attachment" in response.headers["content-disposition"]

        response = client.get(f"/s/{transfer['share_token']}/download/{file_id}", headers={"range": "bytes=1-3"})
        assert response.status_code == 206
        assert response.content == b"ell"


def test_folder_path_metadata_and_preview_allowlist():
    reset_state()
    image = b"pngbytes"
    html = b"<script>x</script>"
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload(client, "photo.png", image, path="gallery/2026/photo.png")
        assert transfer["files"][0]["path"] == "gallery/2026/photo.png"
        assert transfer["files"][0]["preview_kind"] == "image"
        upload_content(client, transfer, image)
        file_id = transfer["files"][0]["file_id"]
        response = client.get(f"/s/{transfer['share_token']}/preview/{file_id}")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["content-disposition"].startswith("inline")
        page = client.get(f"/s/{transfer['share_token']}")
        assert "gallery/2026/photo.png" in page.text
        assert "share-tree-view" in page.text

        blocked = start_upload(client, "page.html", html, path="docs/page.html")
        assert blocked["files"][0]["preview_kind"] == "blocked"
        upload_content(client, blocked, html)
        response = client.get(f"/s/{blocked['share_token']}/preview/{blocked['files'][0]['file_id']}")
        assert response.status_code == 415


def test_download_zip_preserves_tree_paths():
    reset_state()
    content = b"tree"
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload(client, "file.txt", content, path="folder/sub/file.txt")
        upload_content(client, transfer, content)

        response = client.get(f"/s/{transfer['share_token']}/download.zip")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        assert "attachment" in response.headers["content-disposition"]
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            assert archive.namelist() == ["folder/sub/file.txt"]
            assert archive.read("folder/sub/file.txt") == content

        page = client.get(f"/s/{transfer['share_token']}")
        assert "Download all ZIP" in page.text
        assert "Download selected ZIP" in page.text


def test_selected_zip_contains_only_requested_nested_files():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload_many(
            client,
            [
                {"name": "a.txt", "path": "folder/a.txt", "size": 3},
                {"name": "b.txt", "path": "folder/sub/b.txt", "size": 4},
            ],
        )
        upload_many_content(client, transfer, {"folder/a.txt": b"aaa", "folder/sub/b.txt": b"bbbb"})
        selected_id = transfer["files"][1]["file_id"]

        page = client.get(f"/s/{transfer['share_token']}")
        token = csrf_from_form(page.text)
        response = client.post(
            f"/s/{transfer['share_token']}/download.zip",
            data={"csrf_token": token, "file_ids": [selected_id]},
        )
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            assert archive.namelist() == ["folder/sub/b.txt"]
            assert archive.read("folder/sub/b.txt") == b"bbbb"


def test_selected_zip_rejects_empty_invalid_and_foreign_files():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        first = start_upload(client, "one.txt", b"one")
        second = start_upload(client, "two.txt", b"two")
        upload_content(client, first, b"one")
        upload_content(client, second, b"two")

        page = client.get(f"/s/{first['share_token']}")
        token = csrf_from_form(page.text)
        response = client.post(f"/s/{first['share_token']}/download.zip", data={"csrf_token": token})
        assert response.status_code == 400

        response = client.post(
            f"/s/{first['share_token']}/download.zip",
            data={"csrf_token": token, "file_ids": ["missing"]},
        )
        assert response.status_code == 404

        response = client.post(
            f"/s/{first['share_token']}/download.zip",
            data={"csrf_token": token, "file_ids": [second["files"][0]["file_id"]]},
        )
        assert response.status_code == 404


def test_password_locked_selected_zip_requires_unlock():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload(client, "locked.txt", b"lock", password="open-sesame")
        upload_content(client, transfer, b"lock")
        file_id = transfer["files"][0]["file_id"]

        page = client.get(f"/s/{transfer['share_token']}")
        token = csrf_from_form(page.text)
        response = client.post(
            f"/s/{transfer['share_token']}/download.zip",
            data={"csrf_token": token, "file_ids": [file_id]},
        )
        assert response.status_code == 403

        response = client.post(
            f"/s/{transfer['share_token']}/unlock",
            data={"password": "open-sesame", "csrf_token": token},
            follow_redirects=False,
        )
        assert response.status_code == 303
        page = client.get(f"/s/{transfer['share_token']}")
        token = csrf_from_form(page.text)
        response = client.post(
            f"/s/{transfer['share_token']}/download.zip",
            data={"csrf_token": token, "file_ids": [file_id]},
        )
        assert response.status_code == 200
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            assert archive.namelist() == ["locked.txt"]
            assert archive.read("locked.txt") == b"lock"


def test_password_locked_preview_requires_unlock():
    reset_state()
    image = b"img"
    with TestClient(app_module.app) as client:
        login(client)
        transfer = start_upload(client, "locked.png", image, password="open-sesame")
        upload_content(client, transfer, image)
        file_id = transfer["files"][0]["file_id"]

        response = client.get(f"/s/{transfer['share_token']}/preview/{file_id}")
        assert response.status_code == 403

        page = client.get(f"/s/{transfer['share_token']}")
        token = csrf_from_form(page.text)
        response = client.post(
            f"/s/{transfer['share_token']}/unlock",
            data={"password": "open-sesame", "csrf_token": token},
            follow_redirects=False,
        )
        assert response.status_code == 303
        response = client.get(f"/s/{transfer['share_token']}/preview/{file_id}")
        assert response.status_code == 200


def test_limits_password_unlock_expiry_and_path_traversal():
    reset_state()
    content = b"secret"
    with TestClient(app_module.app) as client:
        login(client)
        token = upload_csrf(client)
        response = client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"files": [{"name": "too-big.bin", "size": 65}]},
        )
        assert response.status_code == 413

        response = client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"files": [{"name": "../evil.txt", "size": 5}]},
        )
        assert response.status_code == 400

        response = client.post(
            "/api/uploads/init",
            headers={"x-csrf-token": token},
            json={"files": [{"name": "evil.txt", "path": "safe/../evil.txt", "size": 5}]},
        )
        assert response.status_code == 400

        transfer = start_upload(client, "secret.txt", content, password="open-sesame")
        upload_content(client, transfer, content)
        file_id = transfer["files"][0]["file_id"]

        response = client.get(f"/s/{transfer['share_token']}/download/{file_id}")
        assert response.status_code == 403

        page = client.get(f"/s/{transfer['share_token']}")
        token = csrf_from_form(page.text)
        response = client.post(
            f"/s/{transfer['share_token']}/unlock",
            data={"password": "wrong", "csrf_token": token},
        )
        assert "Wrong password" in response.text
        response = client.post(
            f"/s/{transfer['share_token']}/unlock",
            data={"password": "open-sesame", "csrf_token": token},
            follow_redirects=False,
        )
        assert response.status_code == 303
        response = client.get(f"/s/{transfer['share_token']}/download/{file_id}")
        assert response.status_code == 200
        assert response.content == content

        with app_module.SessionLocal() as db:
            transfer_row = db.query(app_module.Transfer).filter(
                app_module.Transfer.share_token_hash == app_module.hash_token(transfer["share_token"])
            ).first()
            transfer_row.expires_at = app_module.utcnow() - app_module.timedelta(days=1)
            db.commit()
        response = client.get(f"/s/{transfer['share_token']}")
        assert response.status_code == 200
        assert "Link doesn&#39;t exist or has expired." in response.text


def test_invalid_share_link_redirects_home_with_notice():
    reset_state()
    with TestClient(app_module.app) as client:
        login(client)
        response = client.get("/s/not-a-real-link")
        assert response.status_code == 200
        assert "Link doesn&#39;t exist or has expired." in response.text
        assert "Send files" in response.text
