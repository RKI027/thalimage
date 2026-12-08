"""Tests for collection type system (presets, source presets)."""

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient


from tests.helpers import ensure_source, insert_image, scan_source
from thalimage.services.collection_service import get_collection


def _create_source(client: TestClient, image_dir: Path) -> int:
    resp = client.post("/api/v1/sources", json={"path": str(image_dir)})
    return resp.json()["id"]


# --- Service-level tests via API ---


def test_collections_have_type_field(client: TestClient) -> None:
    """Manual collections should have type='manual' by default."""
    resp = client.post("/api/v1/collections", json={"name": "Test"})
    assert resp.status_code == 201
    data = resp.json()
    assert data["type"] == "manual"
    assert data["source_id"] is None


def test_list_collections_filter_by_type(client: TestClient) -> None:
    """Can filter collections by type."""
    client.post("/api/v1/collections", json={"name": "Manual One"})
    client.post("/api/v1/collections", json={"name": "Manual Two"})

    resp = client.get("/api/v1/collections?type=manual")
    assert resp.status_code == 200
    assert len(resp.json()) == 2

    resp = client.get("/api/v1/collections?type=source_preset")
    assert resp.status_code == 200
    assert len(resp.json()) == 0


def test_delete_preset_forbidden(
    client: TestClient, db: sqlite3.Connection, image_dir: Path
) -> None:
    """Deleting a source preset collection should be forbidden."""
    source_id, _ = scan_source(client, image_dir)

    # Find the auto-created preset
    resp = client.get("/api/v1/collections?type=source_preset")
    presets = resp.json()
    assert len(presets) >= 1
    preset_id = presets[0]["id"]

    resp = client.delete(f"/api/v1/collections/{preset_id}")
    assert resp.status_code == 403


def test_rename_preset_forbidden(
    client: TestClient, image_dir: Path
) -> None:
    """Renaming a source preset collection should be forbidden."""
    scan_source(client, image_dir)

    resp = client.get("/api/v1/collections?type=source_preset")
    preset_id = resp.json()[0]["id"]

    resp = client.patch(
        f"/api/v1/collections/{preset_id}", json={"name": "New Name"}
    )
    assert resp.status_code == 403


def test_preset_sort_change_allowed(
    client: TestClient, image_dir: Path
) -> None:
    """Changing sort on a preset should be allowed."""
    scan_source(client, image_dir)

    resp = client.get("/api/v1/collections?type=source_preset")
    preset_id = resp.json()[0]["id"]

    resp = client.patch(
        f"/api/v1/collections/{preset_id}",
        json={"sort_by": "date_modified", "sort_dir": "desc"},
    )
    assert resp.status_code == 200
    assert resp.json()["sort_by"] == "date_modified"


def test_source_preset_has_images_after_scan(
    client: TestClient, image_dir: Path
) -> None:
    """After scanning, the source preset should contain all scanned images."""
    source_id, hashes = scan_source(client, image_dir)

    resp = client.get("/api/v1/collections?type=source_preset")
    presets = [p for p in resp.json() if p["source_id"] == source_id]
    assert len(presets) == 1
    assert presets[0]["image_count"] == len(hashes)


def test_source_preset_created_on_source_creation(
    client: TestClient, image_dir: Path
) -> None:
    """Creating a source should also create its preset collection."""
    source_id = _create_source(client, image_dir)

    resp = client.get("/api/v1/collections?type=source_preset")
    presets = [p for p in resp.json() if p["source_id"] == source_id]
    assert len(presets) == 1
    assert presets[0]["image_count"] == 0  # no scan yet


def test_source_deletion_removes_preset(
    client: TestClient, image_dir: Path
) -> None:
    """Deleting a source should also delete its preset collection."""
    source_id, _ = scan_source(client, image_dir)

    resp = client.get("/api/v1/collections?type=source_preset")
    assert any(p["source_id"] == source_id for p in resp.json())

    client.delete(f"/api/v1/sources/{source_id}")

    resp = client.get("/api/v1/collections?type=source_preset")
    assert not any(p["source_id"] == source_id for p in resp.json())


def test_source_preset_images_served_dynamically(
    client: TestClient, db: sqlite3.Connection, image_dir: Path
) -> None:
    """Source preset images come from a live query, not collection_images rows."""
    source_id, hashes = scan_source(client, image_dir)

    # No collection_images rows should exist for the source preset
    preset_resp = client.get("/api/v1/collections?type=source_preset")
    preset_id = next(p["id"] for p in preset_resp.json() if p["source_id"] == source_id)
    rows = db.execute(
        "SELECT COUNT(*) FROM collection_images WHERE collection_id = ?", (preset_id,)
    ).fetchone()[0]
    assert rows == 0

    # Yet the image listing by collection_id still returns all images
    resp = client.get(f"/api/v1/images?collection_id={preset_id}")
    assert resp.status_code == 200
    assert resp.json()["total_count"] == len(hashes)


def test_collection_members_follows_the_collection_s_type(
    db: sqlite3.Connection,
) -> None:
    """The shared membership view names a preset's source images and a manual
    collection's collection_images rows. Counts, the ELO pool, votes, rankings
    and statistics all read it. It holds one row per place, so an image with
    two copies in a source appears twice; membership tests do not care, and
    aggregates count DISTINCT."""
    sid = ensure_source(db)
    hashes = [insert_image(db, f"img{i:04d}", source_id=sid) for i in range(2)]
    db.execute(
        "INSERT INTO image_locations"
        " (source_id, relative_path, content_hash, filename, file_size, file_modified)"
        " VALUES (?, 'copy.png', ?, 'copy.png', 10, '2024-01-01T00:00:00')",
        (sid, hashes[0]),
    )
    db.execute(
        "INSERT INTO collections (name, type, source_id)"
        " VALUES ('Preset', 'source_preset', ?)",
        (sid,),
    )
    preset = db.execute("SELECT id FROM collections WHERE type = 'source_preset'").fetchone()[0]
    db.execute("INSERT INTO collections (name) VALUES ('Manual')")
    manual = db.execute("SELECT id FROM collections WHERE name = 'Manual'").fetchone()[0]
    db.execute(
        "INSERT INTO collection_images (collection_id, content_hash) VALUES (?, ?)",
        (manual, hashes[1]),
    )
    db.commit()

    def members(collection_id: int) -> set[str]:
        rows = db.execute(
            "SELECT content_hash FROM collection_members WHERE collection_id = ?",
            (collection_id,),
        )
        return {row[0] for row in rows}

    assert members(preset) == set(hashes)
    assert members(manual) == {hashes[1]}


def test_a_preset_counts_an_image_with_several_copies_once(
    db: sqlite3.Connection,
) -> None:
    """Two copies of one image in a source are one member of its preset."""
    sid = ensure_source(db)
    hashes = [insert_image(db, f"img{i:04d}", source_id=sid) for i in range(2)]
    db.execute(
        "INSERT INTO image_locations"
        " (source_id, relative_path, content_hash, filename, file_size, file_modified)"
        " VALUES (?, 'copy.png', ?, 'copy.png', 10, '2024-01-01T00:00:00')",
        (sid, hashes[0]),
    )
    db.execute(
        "INSERT INTO collections (name, type, source_id)"
        " VALUES ('Preset', 'source_preset', ?)",
        (sid,),
    )
    db.commit()

    preset = db.execute("SELECT id FROM collections WHERE type = 'source_preset'").fetchone()[0]
    assert get_collection(db, preset).image_count == 2


def test_get_or_create_preset_idempotent(
    client: TestClient, image_dir: Path
) -> None:
    """Creating a source and scanning twice should not duplicate presets."""
    source_id = _create_source(client, image_dir)

    # Scan twice
    client.post(f"/api/v1/sources/{source_id}/scan")
    client.get(f"/api/v1/sources/{source_id}/scan/status")

    client.post(f"/api/v1/sources/{source_id}/scan")
    client.get(f"/api/v1/sources/{source_id}/scan/status")

    resp = client.get("/api/v1/collections?type=source_preset")
    presets = [p for p in resp.json() if p["source_id"] == source_id]
    assert len(presets) == 1
