"""Collection CRUD service."""

import sqlite3
from typing import Optional

from pydantic import BaseModel


class Collection(BaseModel):
    id: int
    name: str
    parent_id: Optional[int] = None
    type: str = "manual"
    source_id: Optional[int] = None
    sort_by: str = "name"
    sort_dir: str = "asc"
    nsfw: bool = False
    created_at: str
    updated_at: str
    image_count: int = 0
    archived_count: int = 0


class PresetCollectionError(Exception):
    """Source presets follow their source: they cannot be renamed or deleted."""


class CollectionScope(BaseModel):
    """Which images a collection holds, as image-query filters."""

    collection_id: Optional[int] = None  # manual: its collection_images rows
    source_id: Optional[int] = None  # source preset: its source's images


def resolve_scope(conn: sqlite3.Connection, collection_id: int) -> Optional[CollectionScope]:
    """Translate a collection into the filter a listing selects its images
    with: a source preset is its source, any other collection its
    collection_images rows (see the `collection_members` view).
    None if the collection does not exist."""
    coll = get_collection(conn, collection_id)
    if coll is None:
        return None
    if coll.type == "source_preset":
        return CollectionScope(source_id=coll.source_id)
    return CollectionScope(collection_id=collection_id)


def members_sql(collection_id: str) -> str:
    """SELECT content_hash of the images the collection `collection_id` names
    holds, for a bulk `IN`. `collection_id` is a placeholder, a named
    parameter, or a correlated id column, as the query has it."""
    return f"SELECT content_hash FROM collection_members WHERE collection_id = {collection_id}"


def member_sql(collection_id: str, content_hash: str) -> str:
    """SQL condition: the image `content_hash` names is one the collection
    `collection_id` names holds. Cheaper than `members_sql` for a check per
    row; both read the view, so membership is written once."""
    return f"""EXISTS (SELECT 1 FROM collection_members mb
            WHERE mb.collection_id = {collection_id}
            AND mb.content_hash = {content_hash})"""


# image_count is what browsing the collection shows; archived images are
# counted apart, and images whose files are gone not at all. The view has one
# row per place, so the counts are DISTINCT over the image. `{where}` filters
# the collections.
_COUNT_SQL = """
    SELECT c.*,
        COUNT(DISTINCT i.content_hash)
            - COUNT(DISTINCT CASE WHEN i.archived <> 0 THEN i.content_hash END) AS image_count,
        COUNT(DISTINCT CASE WHEN i.archived <> 0 THEN i.content_hash END) AS archived_count
    FROM collections c
    LEFT JOIN collection_members m ON m.collection_id = c.id
    LEFT JOIN images i ON i.content_hash = m.content_hash AND i.deleted = 0
    {where}
    GROUP BY c.id
"""


def list_collections(
    conn: sqlite3.Connection,
    *,
    type: Optional[str] = None,
) -> list[Collection]:
    """List all collections with image counts, optionally filtered by type."""
    if type is not None:
        rows = conn.execute(
            _COUNT_SQL.format(where="WHERE c.type = ?") + " ORDER BY c.name",
            (type,),
        ).fetchall()
    else:
        rows = conn.execute(
            _COUNT_SQL.format(where="") + " ORDER BY c.name"
        ).fetchall()
    return [Collection(**dict(r)) for r in rows]


def get_collection(conn: sqlite3.Connection, collection_id: int) -> Optional[Collection]:
    row = conn.execute(
        _COUNT_SQL.format(where="WHERE c.id = ?"),
        (collection_id,),
    ).fetchone()
    if row is None:
        return None
    return Collection(**dict(row))


def create_collection(
    conn: sqlite3.Connection,
    name: str,
    parent_id: Optional[int] = None,
) -> Collection:
    cursor = conn.execute(
        "INSERT INTO collections (name, parent_id) VALUES (?, ?)",
        (name, parent_id),
    )
    conn.commit()
    assert cursor.lastrowid is not None
    result = get_collection(conn, cursor.lastrowid)
    assert result is not None
    return result


def update_collection(
    conn: sqlite3.Connection,
    collection_id: int,
    *,
    name: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: Optional[str] = None,
    nsfw: Optional[bool] = None,
) -> Optional[Collection]:
    """Update a collection. Returns None if it does not exist; raises
    PresetCollectionError on an attempt to rename a preset."""
    coll = get_collection(conn, collection_id)
    if coll is None:
        return None
    if name is not None and coll.type != "manual":
        raise PresetCollectionError("Cannot rename a preset collection")

    updates = []
    params: list[object] = []
    if name is not None:
        updates.append("name = ?")
        params.append(name)
    if sort_by is not None:
        updates.append("sort_by = ?")
        params.append(sort_by)
    if sort_dir is not None:
        updates.append("sort_dir = ?")
        params.append(sort_dir)
    if nsfw is not None:
        updates.append("nsfw = ?")
        params.append(1 if nsfw else 0)

    if not updates:
        return get_collection(conn, collection_id)

    updates.append("updated_at = datetime('now')")
    params.append(collection_id)
    conn.execute(
        f"UPDATE collections SET {', '.join(updates)} WHERE id = ?",
        params,
    )
    conn.commit()
    return get_collection(conn, collection_id)


def delete_collection(conn: sqlite3.Connection, collection_id: int) -> bool:
    """Delete a collection. Returns False if it does not exist; raises
    PresetCollectionError for a preset."""
    coll = get_collection(conn, collection_id)
    if coll is None:
        return False
    if coll.type != "manual":
        raise PresetCollectionError("Cannot delete a preset collection")
    deleted = purge_collection(conn, collection_id)
    conn.commit()
    return deleted


def purge_collection(conn: sqlite3.Connection, collection_id: int) -> bool:
    """Delete a collection and the rows that reference it, without committing.

    votes and elo_scores reference collections with no ON DELETE action, so
    they go first; child collections move up to the deleted one's parent.
    collection_images cascades. Returns False if there was no such row.
    """
    conn.execute("DELETE FROM votes WHERE collection_id = ?", (collection_id,))
    conn.execute("DELETE FROM elo_scores WHERE collection_id = ?", (collection_id,))
    conn.execute(
        "UPDATE collections SET parent_id ="
        " (SELECT parent_id FROM collections WHERE id = ?) WHERE parent_id = ?",
        (collection_id, collection_id),
    )
    cursor = conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
    return cursor.rowcount > 0


def add_images(
    conn: sqlite3.Connection,
    collection_id: int,
    hashes: list[str],
) -> int:
    """Add images to a collection. Returns the number of rows actually inserted
    (duplicates and unknown hashes don't count). OR IGNORE does not cover
    foreign-key failures, so unknown hashes are filtered out by the SELECT."""
    before = conn.total_changes
    conn.executemany(
        "INSERT OR IGNORE INTO collection_images (collection_id, content_hash)"
        " SELECT ?, content_hash FROM images WHERE content_hash = ?",
        [(collection_id, h) for h in hashes],
    )
    conn.commit()
    return conn.total_changes - before


def remove_images(
    conn: sqlite3.Connection,
    collection_id: int,
    hashes: list[str],
) -> int:
    """Remove images from a collection. Returns number removed."""
    if not hashes:
        return 0
    placeholders = ",".join("?" * len(hashes))
    cursor = conn.execute(
        f"DELETE FROM collection_images WHERE collection_id = ? AND content_hash IN ({placeholders})",
        [collection_id, *hashes],
    )
    conn.commit()
    return cursor.rowcount


def get_or_create_source_preset(
    conn: sqlite3.Connection,
    source_id: int,
    name: str,
) -> Collection:
    """Get or create a source preset collection."""
    row = conn.execute(
        "SELECT id FROM collections WHERE source_id = ? AND type = 'source_preset'",
        (source_id,),
    ).fetchone()
    if row is not None:
        result = get_collection(conn, row["id"])
        assert result is not None
        return result

    cursor = conn.execute(
        "INSERT INTO collections (name, type, source_id) VALUES (?, 'source_preset', ?)",
        (name, source_id),
    )
    conn.commit()
    assert cursor.lastrowid is not None
    result = get_collection(conn, cursor.lastrowid)
    assert result is not None
    return result


