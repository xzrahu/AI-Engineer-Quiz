import csv
import io
import json
import threading
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

SPECIAL_TAG = 'press, "港口"'
CSV_FIELDS = ["uuid", "title", "description", "filename", "media_type", "tags", "created_at"]


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    from keepstack import db, ingest
    from keepstack.app import app
    from keepstack.config import config

    for key, path in {
        "data_dir": tmp_path,
        "db_path": tmp_path / "test.db",
        "blob_dir": tmp_path / "blobs",
        "thumb_dir": tmp_path / "thumbnails",
        "cache_dir": tmp_path / "cache",
        "admin_user": "quiz-test-admin",
        "admin_password": "quiz-test-password",
    }.items():
        monkeypatch.setattr(config, key, path)
    monkeypatch.setattr(db, "_local", threading.local())
    db.init_db()
    conn = db.get_conn()
    conn.executemany(
        "INSERT INTO collections (id, uuid, name, created_at) VALUES (?, ?, ?, '2026-01-01')",
        [(1, "outreach", "Outreach"), (2, "other", "Other")],
    )

    def add(uuid, tags, *, day=2, title='Harbor, "港口"', media="image", collection=1, status="active"):
        created = f"2026-01-{day:02}T00:00:00Z"
        cur = conn.execute(
            """INSERT INTO assets (uuid, sha256, title, description, filename, media_type,
                                   status, storage_key, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid, uuid, title, '第一行\n第二行, "quoted"', f"{uuid}.jpg", media, status, uuid, created, created),
        )
        asset_id = cur.lastrowid
        conn.execute("INSERT INTO collection_assets (collection_id, asset_id) VALUES (?, ?)",
                     (collection, asset_id))
        for tag in tags:
            conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
            conn.execute("INSERT INTO asset_tags (asset_id, tag_id) SELECT ?, id FROM tags WHERE name = ?",
                         (asset_id, tag))
        ingest.reindex_fts(asset_id)

    for uuid, day in [("a", 1), ("b", 2), ("c", 2), ("d", 2), ("e", 3)]:
        add(uuid, ["approved", "campaign", SPECIAL_TAG], day=day)
    add("internal", ["approved", "campaign", "internal"])
    add("draft", ["approved", "campaign", "draft"])
    add("partial", ["approved", "campaign-plus"])
    add("wrong-collection", ["approved", "campaign"], collection=2)
    add("wrong-keyword", ["approved", "campaign"], title="Hilltop")
    add("wrong-media", ["approved", "campaign"], media="video")
    add("deleted", ["approved", "campaign"], status="deleted")

    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": config.admin_user, "password": config.admin_password})
        assert login.status_code == 200
        client.headers["Authorization"] = "Bearer " + login.json()["token"]
        yield client
    conn.close()


FILTERS = {
    "q": '"harbor"!', "collection_id": 1, "media_type": "image",
    "include_tags": [" APPROVED ", "campaign", "approved"],
    "exclude_tags": ["internal", "draft", "Internal"],
}


def page(client, **params):
    result = client.get("/api/assets", params=params)
    assert result.status_code == 200, result.text
    return result.json()


def export(client, **params):
    result = client.get("/api/assets/export.csv", params=params)
    assert result.status_code == 200, result.text
    assert result.headers["content-type"].startswith("text/csv")
    assert result.headers["content-disposition"] == 'attachment; filename="keepstack-assets.csv"'
    reader = csv.DictReader(io.StringIO(result.content.decode("utf-8-sig"), newline=""))
    assert reader.fieldnames == CSV_FIELDS
    return list(reader)


@pytest.mark.parametrize(("sort", "expected"), [("oldest", list("abcde")), ("newest", list("edcba"))])
def test_combined_filters_have_stable_pages_and_matching_csv(catalog, sort, expected):
    ids = []
    for offset in (0, 2, 4, 6):
        data = page(catalog, **FILTERS, sort=sort, limit=2, offset=offset)
        assert data["total"] == 5
        ids.extend(item["uuid"] for item in data["items"])
    assert ids == expected
    rows = export(catalog, **FILTERS, sort=sort, limit=2, offset=2)
    assert [row["uuid"] for row in rows] == ids
    assert rows[0]["title"] == 'Harbor, "港口"'
    assert rows[0]["description"] == '第一行\n第二行, "quoted"'
    assert json.loads(rows[0]["tags"]) == ["approved", "campaign", SPECIAL_TAG]


def test_blank_and_special_input(catalog):
    assert page(catalog, q="  \t ", **{k: v for k, v in FILTERS.items() if k != "q"})["total"] == 6
    assert page(catalog, q="!*\"()")["total"] == 0
    assert page(catalog, include_tags=[SPECIAL_TAG])["total"] == 5
    assert page(catalog, include_tags=["press"])["total"] == 0
    assert page(catalog, status="deleted")["total"] == 11
    assert page(catalog, q="harbor", collection_id=1, tag="CAMPAIGN", media_type="image")["total"] == 7
    assert page(catalog, include_tags=["Campaign"], exclude_tags=[" campaign "])["total"] == 0
    assert export(catalog, include_tags=["Campaign"], exclude_tags=[" campaign "]) == []


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": -1}, {"limit": 201}, {"offset": -1}, {"offset": "abc"},
                                    {"offset": 2**63}])
def test_invalid_pagination(catalog, params):
    assert catalog.get("/api/assets", params=params).status_code == 422


def test_export_requires_login(catalog):
    catalog.headers.pop("Authorization")
    assert catalog.get("/api/assets/export.csv").status_code == 401


def test_asset_edits_appear_in_both_keyword_and_tag_search(catalog):
    assert catalog.patch("/api/assets/a", json={"title": "Lantern", "description": "breakwater beacon"}).status_code == 200
    assert page(catalog, **FILTERS)["total"] == 4
    assert "a" not in [row["uuid"] for row in export(catalog, **FILTERS)]
    assert page(catalog, q="lantern")["items"][0]["uuid"] == "a"
    assert export(catalog, q="breakwater")[0]["description"] == "breakwater beacon"

    assert catalog.post("/api/assets/a/tags", json={"name": " FreshLabel "}).status_code == 200
    assert page(catalog, q="freshlabel", include_tags=["freshlabel"])["total"] == 1
    assert "freshlabel" in json.loads(export(catalog, include_tags=["FreshLabel"])[0]["tags"])
    assert catalog.delete("/api/assets/a/tags/freshlabel").status_code == 200
    assert page(catalog, q="freshlabel")["total"] == 0
    assert export(catalog, include_tags=["freshlabel"]) == []


def test_tag_with_slash_can_be_removed(catalog):
    tag = "freshlabel/港口"
    url = "/api/assets/a/tags"
    assert catalog.post(url, json={"name": tag}).status_code == 200
    assert page(catalog, include_tags=[tag])["total"] == 1
    assert catalog.delete(f"{url}/{quote(tag, safe='')}").status_code == 200
    assert page(catalog, q="freshlabel")["total"] == 0
    assert export(catalog, include_tags=[tag]) == []
