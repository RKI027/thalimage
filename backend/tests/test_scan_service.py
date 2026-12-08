"""Integration tests for the scan service."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image

from tests.helpers import insert_image, oriented_jpeg, requires_ffmpeg
from thalimage.core.metadata import ANIMATION_VERSION, EXTRACTOR_VERSION
from thalimage.core.previews import preview_path
from thalimage.core.thumbnails import thumbnail_path
from thalimage.core.perceptual_hash import PERCEPTUAL_HASH_VERSION
from thalimage.core.picture_hash import HASH_VERSION
from thalimage.db.engine import connect, migrate
from thalimage.services.scan_service import ScanResult, run_scan


def _setup_source(conn: sqlite3.Connection, path: Path) -> int:
    """Insert a source row and return its id."""
    conn.execute(
        "INSERT INTO sources (path, label, recursive) VALUES (?, ?, ?)",
        (str(path), "test", True),
    )
    conn.commit()
    row = conn.execute("SELECT id FROM sources WHERE path = ?", (str(path),)).fetchone()
    return row["id"]


def test_scan_indexes_images(tmp_path: Path) -> None:
    """Full scan pipeline: discover → hash → metadata → thumbnail → DB."""
    # Setup: images on disk
    img_dir = tmp_path / "photos"
    img_dir.mkdir()
    Image.new("RGB", (100, 80), "red").save(img_dir / "red.png")
    Image.new("RGB", (200, 150), "blue").save(img_dir / "blue.jpg")

    # Setup: DB
    conn = connect(tmp_path / "test.db")
    migrate(conn)
    source_id = _setup_source(conn, img_dir)

    thumb_dir = tmp_path / "thumbs"
    result = run_scan(conn, source_id, thumb_dir)

    assert result.scanned == 2
    assert result.added == 2
    assert result.errors == 0

    # Verify images in DB
    rows = conn.execute("SELECT * FROM images ORDER BY filename").fetchall()
    assert len(rows) == 2

    blue = [r for r in rows if r["filename"] == "blue.jpg"][0]
    assert blue["width"] == 200
    assert blue["height"] == 150
    assert blue["thumb_generated"] == 1
    assert len(blue["content_hash"]) == 64

    red = [r for r in rows if r["filename"] == "red.png"][0]
    assert red["width"] == 100
    assert red["height"] == 80

    # Verify thumbnails exist on disk
    for row in rows:
        h = row["content_hash"]
        thumb = thumb_dir / h[:2] / f"{h}.webp"
        assert thumb.exists()

    conn.close()


def test_scan_skips_unchanged_files(tmp_path: Path) -> None:
    """Second scan should skip files that haven't changed."""
    img_dir = tmp_path / "photos"
    img_dir.mkdir()
    Image.new("RGB", (50, 50), "green").save(img_dir / "g.png")

    conn = connect(tmp_path / "test.db")
    migrate(conn)
    source_id = _setup_source(conn, img_dir)
    thumb_dir = tmp_path / "thumbs"

    r1 = run_scan(conn, source_id, thumb_dir)
    assert r1.added == 1

    r2 = run_scan(conn, source_id, thumb_dir)
    assert r2.scanned == 1
    assert r2.added == 0
    assert r2.skipped == 1

    conn.close()


def test_scan_marks_deleted_files(tmp_path: Path) -> None:
    """Files removed from disk should be marked deleted in DB."""
    img_dir = tmp_path / "photos"
    img_dir.mkdir()
    img_path = img_dir / "temp.png"
    Image.new("RGB", (10, 10), "white").save(img_path)
    # A second file stays: a scan that finds nothing at all is refused.
    Image.new("RGB", (10, 10), "black").save(img_dir / "keep.png")

    conn = connect(tmp_path / "test.db")
    migrate(conn)
    source_id = _setup_source(conn, img_dir)
    thumb_dir = tmp_path / "thumbs"

    run_scan(conn, source_id, thumb_dir)
    assert conn.execute("SELECT COUNT(*) FROM images WHERE deleted=0").fetchone()[0] == 2

    # Remove the file
    img_path.unlink()
    run_scan(conn, source_id, thumb_dir)
    assert conn.execute("SELECT COUNT(*) FROM images WHERE deleted=1").fetchone()[0] == 1

    conn.close()


def test_scan_extracts_metadata(tmp_path: Path) -> None:
    """Metadata should be extracted and stored."""
    img_dir = tmp_path / "photos"
    img_dir.mkdir()
    Image.new("RGB", (30, 20), "cyan").save(img_dir / "c.png")

    conn = connect(tmp_path / "test.db")
    migrate(conn)
    source_id = _setup_source(conn, img_dir)
    thumb_dir = tmp_path / "thumbs"

    run_scan(conn, source_id, thumb_dir)

    meta = conn.execute("SELECT * FROM file_metadata").fetchone()
    assert meta is not None
    assert meta["content_hash"] is not None

    conn.close()


# --- TST-002: changed files, bad files, videos ---


def _scan_setup(tmp_path: Path) -> tuple[sqlite3.Connection, Path, int, Path]:
    img_dir = tmp_path / "photos"
    img_dir.mkdir()
    conn = connect(tmp_path / "test.db")
    migrate(conn)
    return conn, img_dir, _setup_source(conn, img_dir), tmp_path / "thumbs"


def _live(conn: sqlite3.Connection) -> dict[str, str]:
    """relative_path -> content_hash of the live (not deleted) images."""
    return {
        r["relative_path"]: r["content_hash"]
        for r in conn.execute("SELECT relative_path, content_hash FROM images WHERE deleted = 0")
    }


def test_modified_file_replaces_its_old_content(tmp_path: Path) -> None:
    import os

    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    path = img_dir / "edit.png"
    Image.new("RGB", (10, 10), "red").save(path)
    run_scan(conn, source_id, thumbs)
    old_hash = _live(conn)["edit.png"]

    Image.new("RGB", (12, 10), "blue").save(path)
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 10))
    result = run_scan(conn, source_id, thumbs)

    assert (result.added, result.skipped) == (1, 0)
    new_hash = _live(conn)["edit.png"]
    assert new_hash != old_hash
    deleted = conn.execute(
        "SELECT deleted FROM images WHERE content_hash = ?", (old_hash,)
    ).fetchone()[0]
    assert deleted == 1
    width = conn.execute("SELECT width FROM images WHERE content_hash = ?", (new_hash,)).fetchone()[0]
    assert width == 12
    conn.close()


def test_corrupt_file_counts_an_error_and_the_scan_goes_on(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "good.png")
    (img_dir / "broken.png").write_bytes(b"\x89PNG not really")

    result = run_scan(conn, source_id, thumbs)

    assert (result.scanned, result.added, result.errors) == (2, 1, 1)
    assert set(_live(conn)) == {"good.png"}
    conn.close()


@requires_ffmpeg
def test_video_is_indexed_with_a_thumbnail(tmp_path: Path, sample_mp4: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    sample_mp4.rename(img_dir / "clip.mp4")

    result = run_scan(conn, source_id, thumbs)

    assert (result.added, result.errors) == (1, 0)
    row = conn.execute("SELECT * FROM images").fetchone()
    assert (row["width"], row["height"], row["format"]) == (64, 48, "MP4")
    assert (thumbs / row["content_hash"][:2] / f"{row['content_hash']}.webp").exists()
    assert conn.execute("SELECT COUNT(*) FROM file_metadata").fetchone()[0] == 1
    conn.close()


@pytest.mark.parametrize(
    ("name", "fmt"),
    [("red.tif", "TIFF"), ("green.jpe", "JPEG"), ("blue.jfif", "JPEG")],
)
def test_scan_indexes_the_other_names_of_supported_images(
    tmp_path: Path, name: str, fmt: str
) -> None:
    """A TIFF or JPEG is the same image whatever its name; the scan indexes
    the short and alternate extensions too, and their sidecars attach."""
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (100, 80), "red").save(img_dir / name, format=fmt)
    sidecar_path = f"{Path(name).stem}.txt"
    (img_dir / sidecar_path).write_text("steps: 20")

    result = run_scan(conn, source_id, thumbs)

    assert (result.added, result.errors) == (1, 0)
    row = conn.execute("SELECT * FROM images").fetchone()
    assert (row["filename"], row["format"]) == (name, fmt)
    assert (thumbs / row["content_hash"][:2] / f"{row['content_hash']}.webp").exists()
    sidecar = conn.execute(
        "SELECT orphan FROM sidecars WHERE relative_path = ?", (sidecar_path,)
    ).fetchone()
    assert sidecar["orphan"] == 0
    conn.close()


@requires_ffmpeg
def test_video_with_the_m4v_extension_is_indexed(tmp_path: Path, sample_mp4: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    sample_mp4.rename(img_dir / "clip.m4v")

    result = run_scan(conn, source_id, thumbs)

    assert (result.added, result.errors) == (1, 0)
    row = conn.execute("SELECT * FROM images").fetchone()
    assert (row["format"], row["width"], row["height"]) == ("M4V", 64, 48)
    assert (thumbs / row["content_hash"][:2] / f"{row['content_hash']}.webp").exists()
    conn.close()


def test_video_without_ffmpeg_is_skipped_as_an_error(tmp_path: Path, monkeypatch) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    (img_dir / "clip.mp4").write_bytes(b"whatever")
    Image.new("RGB", (10, 10), "red").save(img_dir / "pic.png")
    monkeypatch.setattr("thalimage.services.scan_service.ffmpeg_available", lambda: False)

    result = run_scan(conn, source_id, thumbs)

    assert (result.added, result.errors) == (1, 1)
    assert set(_live(conn)) == {"pic.png"}
    conn.close()


# --- GEN-001: the scan never holds the write lock while it works ---


def test_other_connections_can_write_while_a_scan_runs(tmp_path: Path, monkeypatch) -> None:
    # Small batches, so writes happen mid-scan and are checked too.
    monkeypatch.setattr("thalimage.services.scan_service.BATCH_FILES", 2)
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    for i in range(5):
        Image.new("RGB", (10 + i, 10), "red").save(img_dir / f"{i}.png")
    other = connect(tmp_path / "test.db")
    other.execute("PRAGMA busy_timeout = 0")  # fail at once if locked
    writes: list[int] = []

    def on_progress(**kw: object) -> None:
        if kw.get("current"):
            other.execute(
                "INSERT INTO settings (key, value) VALUES (?, 'x')", (f"k{kw['current']}",)
            )
            other.commit()
            writes.append(int(kw["current"]))  # type: ignore[call-overload]

    result = run_scan(conn, source_id, thumbs, progress_callback=on_progress)

    assert result.added == 5
    assert writes == [1, 2, 3, 4, 5]
    other.close()
    conn.close()


# --- GEN-007: an unreachable source fails instead of deleting its images ---


def test_missing_source_folder_fails_and_deletes_nothing(tmp_path: Path) -> None:
    import shutil

    import pytest

    from thalimage.core.scanner import SourceUnavailable

    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "a.png")
    run_scan(conn, source_id, thumbs)
    shutil.rmtree(img_dir)

    with pytest.raises(SourceUnavailable):
        run_scan(conn, source_id, thumbs)
    assert conn.execute("SELECT COUNT(*) FROM images WHERE deleted = 1").fetchone()[0] == 0
    conn.close()


def test_emptied_source_folder_fails_and_deletes_nothing(tmp_path: Path) -> None:
    """An unmounted share often leaves its mount point behind as an empty
    directory: that must not read as "every file was deleted"."""
    import pytest

    from thalimage.core.scanner import SourceUnavailable

    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "a.png")
    run_scan(conn, source_id, thumbs)
    (img_dir / "a.png").unlink()

    with pytest.raises(SourceUnavailable, match="mounted"):
        run_scan(conn, source_id, thumbs)
    assert conn.execute("SELECT COUNT(*) FROM images WHERE deleted = 1").fetchone()[0] == 0
    conn.close()


def test_unreadable_subfolder_keeps_its_images(tmp_path: Path, monkeypatch) -> None:
    import os

    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    (img_dir / "sub").mkdir()
    Image.new("RGB", (10, 10), "red").save(img_dir / "top.png")
    Image.new("RGB", (11, 10), "blue").save(img_dir / "sub" / "deep.png")
    run_scan(conn, source_id, thumbs)

    real_scandir = os.scandir

    def scandir(path: object = ".") -> object:
        if Path(str(path)) == img_dir / "sub":
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "scandir", scandir)
    run_scan(conn, source_id, thumbs)

    assert set(_live(conn)) == {"top.png", str(Path("sub") / "deep.png")}
    conn.close()


def test_unreadable_file_keeps_its_image(tmp_path: Path, monkeypatch) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "a.png")
    run_scan(conn, source_id, thumbs)
    # Touch it so the scan re-reads it, then make reading fail.
    import os

    st = (img_dir / "a.png").stat()
    os.utime(img_dir / "a.png", (st.st_atime, st.st_mtime + 5))

    def boom(path: Path) -> str:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr("thalimage.services.scan_service.picture_hash", boom)
    result = run_scan(conn, source_id, thumbs)

    assert result.errors == 1
    assert set(_live(conn)) == {"a.png"}
    conn.close()


# --- AI metadata reaches the database, and older extractions are redone ---


def _a1111_png(path: Path) -> None:
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text("parameters", "a lighthouse\nNegative prompt: fog\nSteps: 20, Sampler: Euler a, Seed: 1")
    Image.new("RGB", (10, 10), "red").save(path, pnginfo=info)


def test_scan_stores_the_generation_prompt(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _a1111_png(img_dir / "gen.png")

    run_scan(conn, source_id, thumbs)

    row = conn.execute("SELECT ai_tool, prompt, negative_prompt FROM file_metadata").fetchone()
    assert tuple(row) == ("AUTOMATIC1111", "a lighthouse", "fog")
    conn.close()


def test_images_from_an_older_extractor_are_read_again_once(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _a1111_png(img_dir / "gen.png")
    run_scan(conn, source_id, thumbs)
    # As 0.5.0 left it: the row exists, extracted by version 0, prompt empty.
    conn.execute("UPDATE file_metadata SET extractor_version = 0, prompt = NULL")
    conn.commit()

    again = run_scan(conn, source_id, thumbs)
    assert (again.added, again.skipped) == (1, 0)
    assert conn.execute("SELECT prompt FROM file_metadata").fetchone()[0] == "a lighthouse"

    settled = run_scan(conn, source_id, thumbs)
    assert (settled.added, settled.skipped) == (0, 1)
    conn.close()


def test_scan_stores_the_displayed_size_of_an_oriented_photo(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    oriented_jpeg(img_dir / "phone.jpg", orientation=6)  # stored 40x20

    run_scan(conn, source_id, thumbs)

    row = conn.execute("SELECT * FROM images").fetchone()
    assert (row["width"], row["height"]) == (20, 40)
    assert row["aspect_ratio"] == pytest.approx(0.5)
    with Image.open(thumbnail_path(thumbs, row["content_hash"])) as thumb:
        assert (thumb.width, thumb.height) == (20, 40)
    conn.close()


def test_a_re_read_rebuilds_the_thumbnail_and_drops_the_previews(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    previews = tmp_path / "previews"
    previews.mkdir()
    oriented_jpeg(img_dir / "phone.jpg", orientation=6)
    run_scan(conn, source_id, thumbs, preview_dir=previews)

    content_hash = conn.execute("SELECT content_hash FROM images").fetchone()[0]
    thumb = thumbnail_path(thumbs, content_hash)
    preview = preview_path(previews, content_hash, 1280)
    preview.parent.mkdir(parents=True)
    # What the version before the fix wrote: the stored sides, and a preview
    # nothing would rebuild while it exists.
    Image.new("RGB", (40, 20), "red").save(thumb, format="WEBP")
    preview.write_bytes(b"stale")
    conn.execute("UPDATE file_metadata SET extractor_version = 0")
    conn.commit()

    again = run_scan(conn, source_id, thumbs, preview_dir=previews)

    assert (again.added, again.skipped) == (1, 0)
    with Image.open(thumb) as rebuilt:
        assert (rebuilt.width, rebuilt.height) == (20, 40)
    assert not preview.exists()
    conn.close()


def _tagged_jpeg(path: Path, *keywords: str, rating: str | None = None) -> None:
    from tests.test_metadata import _xmp

    Image.new("RGB", (8, 8), "white").save(path, format="JPEG", xmp=_xmp(*keywords, rating=rating))


def _tag_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT t.name FROM image_tags it JOIN tags t ON t.id = it.tag_id"
    )}


def test_scan_tags_images_with_their_file_keywords_and_rating(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _tagged_jpeg(img_dir / "a.jpg", "stable diffusion", "beach", rating="5")

    run_scan(conn, source_id, thumbs)

    assert _tag_names(conn) == {"stable diffusion", "beach", "rating:5"}
    conn.close()


def test_file_keywords_named_like_folder_tags_are_not_imported(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _tagged_jpeg(img_dir / "a.jpg", "beach", "folder:holidays", "FOLDER:x")

    run_scan(conn, source_id, thumbs)

    assert _tag_names(conn) == {"beach"}
    conn.close()


def test_file_keywords_join_an_existing_tag_whatever_its_case(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    conn.execute("INSERT INTO tags (name) VALUES ('Beach')")
    conn.commit()
    _tagged_jpeg(img_dir / "a.jpg", "beach")

    run_scan(conn, source_id, thumbs)

    assert _tag_names(conn) == {"Beach"}
    assert conn.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 1
    conn.close()


def test_a_removed_file_tag_stays_removed_when_the_file_is_read_again(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _tagged_jpeg(img_dir / "a.jpg", "beach", "fox")
    run_scan(conn, source_id, thumbs)
    conn.execute(
        "DELETE FROM image_tags WHERE tag_id = (SELECT id FROM tags WHERE name = 'beach')"
    )
    conn.execute("UPDATE file_metadata SET extractor_version = 0")
    conn.commit()

    again = run_scan(conn, source_id, thumbs)

    assert again.added == 1
    assert _tag_names(conn) == {"fox"}
    conn.close()


def test_a_re_read_adds_file_tags_not_imported_before(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _tagged_jpeg(img_dir / "a.jpg", "beach", rating="2")
    run_scan(conn, source_id, thumbs)
    # As an extractor that read keywords but not ratings would have left it.
    conn.execute("DELETE FROM image_tags WHERE tag_id = (SELECT id FROM tags WHERE name = 'rating:2')")
    conn.execute("UPDATE file_metadata SET extractor_version = 0")
    conn.execute("UPDATE images SET file_tags = '[\"beach\"]'")
    conn.commit()

    run_scan(conn, source_id, thumbs)

    assert _tag_names(conn) == {"beach", "rating:2"}
    conn.close()


def test_the_same_file_twice_is_tagged_once(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _tagged_jpeg(img_dir / "a.jpg", "beach")
    (img_dir / "b.jpg").write_bytes((img_dir / "a.jpg").read_bytes())

    run_scan(conn, source_id, thumbs)

    assert conn.execute("SELECT COUNT(*) FROM image_tags").fetchone()[0] == 1
    conn.close()


def _sidecar_counts(result: ScanResult) -> tuple[int, int, int]:
    return result.sidecars_added, result.sidecars_changed, result.sidecars_removed


def _rewrite(path: Path, text: str) -> None:
    """Write `text` and move the modification time on, as a later edit would."""
    import os

    path.write_text(text)
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 10))


def test_a_scan_counts_the_sidecars_added_changed_and_removed(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "a.png")
    (img_dir / "a.txt").write_text("steps: 20")
    (img_dir / "a.png.json").write_text("{}")
    first = run_scan(conn, source_id, thumbs)

    _rewrite(img_dir / "a.txt", "steps: 30")
    (img_dir / "a.png.json").unlink()
    second = run_scan(conn, source_id, thumbs)

    assert _sidecar_counts(first) == (2, 0, 0)
    assert second.skipped == 1
    assert _sidecar_counts(second) == (0, 1, 1)
    conn.close()


def test_a_sidecar_touched_but_saying_the_same_has_not_changed(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "a.png")
    (img_dir / "a.txt").write_text("steps: 20")
    run_scan(conn, source_id, thumbs)

    _rewrite(img_dir / "a.txt", "steps: 20")

    assert _sidecar_counts(run_scan(conn, source_id, thumbs)) == (0, 0, 0)
    conn.close()


def test_an_unreadable_subfolder_keeps_its_sidecars(tmp_path: Path, monkeypatch) -> None:
    import os

    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    (img_dir / "sub").mkdir()
    Image.new("RGB", (10, 10), "red").save(img_dir / "top.png")
    Image.new("RGB", (11, 10), "blue").save(img_dir / "sub" / "deep.png")
    (img_dir / "sub" / "deep.txt").write_text("steps: 20")
    run_scan(conn, source_id, thumbs)

    real_scandir = os.scandir

    def scandir(path: object = ".") -> object:
        if Path(str(path)) == img_dir / "sub":
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "scandir", scandir)

    assert _sidecar_counts(run_scan(conn, source_id, thumbs)) == (0, 0, 0)
    conn.close()


def test_a_sidecar_that_cannot_be_read_is_kept_and_counted_as_an_error(
    tmp_path: Path, monkeypatch
) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.new("RGB", (10, 10), "red").save(img_dir / "a.png")
    (img_dir / "a.txt").write_text("steps: 20")
    run_scan(conn, source_id, thumbs)
    _rewrite(img_dir / "a.txt", "steps: 30")

    def boom(path: Path) -> str:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr("thalimage.services.scan_service.digest", boom)
    result = run_scan(conn, source_id, thumbs)

    assert result.errors == 1
    assert _sidecar_counts(result) == (0, 0, 0)
    conn.close()


def test_scan_stores_the_perceptual_hash_of_a_still(tmp_path: Path) -> None:
    from thalimage.core.perceptual_hash import perceptual_hash

    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.effect_mandelbrot((64, 64), (-2, -1.5, 1, 1.5), 50).save(img_dir / "a.png")

    run_scan(conn, source_id, thumbs)

    stored = conn.execute("SELECT perceptual_hash FROM images").fetchone()[0]
    assert stored == perceptual_hash(img_dir / "a.png")
    conn.close()


@requires_ffmpeg
def test_a_video_has_no_perceptual_hash_and_is_not_read_again(
    tmp_path: Path, sample_mp4: Path
) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    sample_mp4.rename(img_dir / "clip.mp4")

    run_scan(conn, source_id, thumbs)

    assert conn.execute("SELECT perceptual_hash FROM images").fetchone()[0] is None
    assert run_scan(conn, source_id, thumbs).skipped == 1
    conn.close()


def _indexed_video(conn: sqlite3.Connection, img_dir: Path, source_id: int) -> Path:
    """Seed a video as a scan left it: unchanged, every version current."""
    path = img_dir / "clip.mp4"
    path.write_bytes(b"x" * 1000)
    content_hash, file_hash = "a" * 64, "b" * 64
    modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    insert_image(
        conn,
        content_hash,
        source_id=source_id,
        filename=path.name,
        format="MP4",
        file_modified=modified,
    )
    conn.execute(
        "UPDATE image_locations SET file_size = ?, file_hash = ?, hash_version = ?"
        " WHERE source_id = ? AND relative_path = ?",
        (path.stat().st_size, file_hash, HASH_VERSION, source_id, path.name),
    )
    conn.execute(
        "UPDATE images SET perceptual_hash_version = ?, animation_version = ?"
        " WHERE content_hash = ?",
        (PERCEPTUAL_HASH_VERSION, ANIMATION_VERSION, content_hash),
    )
    conn.execute(
        "INSERT INTO file_metadata (file_hash, content_hash, extractor_version)"
        " VALUES (?, ?, ?)",
        (file_hash, content_hash, EXTRACTOR_VERSION),
    )
    conn.commit()
    return path


@pytest.mark.parametrize("constant", ["PERCEPTUAL_HASH_VERSION", "ANIMATION_VERSION"])
def test_a_version_bump_does_not_reread_a_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, constant: str
) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    _indexed_video(conn, img_dir, source_id)
    monkeypatch.setattr(f"thalimage.services.scan_service.{constant}", 99)

    result = run_scan(conn, source_id, thumbs)

    assert (result.added, result.skipped, result.errors) == (0, 1, 0)
    assert conn.execute("SELECT deleted FROM images").fetchone()[0] == 0
    conn.close()


def test_a_known_video_keeps_its_location_when_it_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    path = img_dir / "clip.mp4"
    path.write_bytes(b"x" * 1000)
    # As a scan left it, but the file changed since, so it must be read again.
    insert_image(conn, "a" * 64, source_id=source_id, filename=path.name, format="MP4")
    monkeypatch.setattr("thalimage.services.scan_service.ffmpeg_available", lambda: False)

    result = run_scan(conn, source_id, thumbs)

    assert result.errors == 1
    assert conn.execute("SELECT COUNT(*) FROM image_locations").fetchone()[0] == 1
    assert conn.execute("SELECT deleted FROM images").fetchone()[0] == 0
    conn.close()


def test_scan_records_animation_and_rereads_only_gifs(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    frames = [Image.new("RGB", (8, 8), color) for color in ("red", "blue")]
    frames[0].save(
        img_dir / "loop.gif",
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
    )
    Image.new("RGB", (8, 8), "green").save(img_dir / "still.gif", format="GIF")
    Image.new("RGB", (8, 8), "white").save(img_dir / "still.png")

    run_scan(conn, source_id, thumbs)

    animated = {
        row["filename"]: row["animated"]
        for row in conn.execute("SELECT filename, animated FROM images")
    }
    assert animated == {"loop.gif": 1, "still.gif": 0, "still.png": 0}

    # As a scan before animation detection left the GIFs.
    conn.execute("UPDATE images SET animated = 0, animation_version = 0 WHERE format = 'GIF'")
    conn.commit()
    again = run_scan(conn, source_id, thumbs)
    assert (again.added, again.skipped) == (2, 1)
    assert conn.execute(
        "SELECT animated FROM images WHERE filename = 'loop.gif'"
    ).fetchone()[0] == 1

    settled = run_scan(conn, source_id, thumbs)
    assert (settled.added, settled.skipped) == (0, 3)
    conn.close()


def test_images_scanned_before_the_perceptual_hash_get_one_once(tmp_path: Path) -> None:
    conn, img_dir, source_id, thumbs = _scan_setup(tmp_path)
    Image.effect_mandelbrot((64, 64), (-2, -1.5, 1, 1.5), 50).save(img_dir / "a.png")
    run_scan(conn, source_id, thumbs)
    # As a scan before the perceptual hash left it.
    conn.execute("UPDATE images SET perceptual_hash = NULL, perceptual_hash_version = 0")
    conn.commit()

    again = run_scan(conn, source_id, thumbs)
    assert (again.added, again.skipped) == (1, 0)
    assert conn.execute("SELECT perceptual_hash FROM images").fetchone()[0] is not None

    settled = run_scan(conn, source_id, thumbs)
    assert (settled.added, settled.skipped) == (0, 1)
    conn.close()
