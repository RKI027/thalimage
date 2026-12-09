"""Shared test fixtures."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from thalimage.app import create_app
from thalimage.config import get_settings
from thalimage.core.derived_files import DerivedDirs
from thalimage.deps import (
    get_backup_scheduler,
    get_db,
    get_preview_dir,
    get_scan_manager,
    get_thumb_dir,
    get_video_dir,
    open_db,
)
from thalimage.db.engine import connect, migrate
from thalimage.services.db_backup import BackupScheduler
from thalimage.services.scan_manager import ScanManager


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep every test off the real ~/.thalimage: the app's startup (and
    any Settings()) gets a temporary data dir and no local config.toml."""
    data_dir = tmp_path / "data"
    monkeypatch.setenv("THALIMAGE_DATA_DIR", str(data_dir))
    monkeypatch.setattr("thalimage.config.default_data_dir", lambda: data_dir)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def db(tmp_path: Path):
    """A migrated in-memory-like SQLite connection."""
    conn = connect(tmp_path / "test.db", check_same_thread=False)
    migrate(conn)
    yield conn
    conn.close()


@pytest.fixture
def derived_dirs(tmp_path: Path) -> DerivedDirs:
    """Where the app derives files, as the `client` fixture hands it."""
    return DerivedDirs(
        thumbs=tmp_path / "thumbs", previews=tmp_path / "previews", videos=tmp_path / "videos"
    )


@pytest.fixture
def client(db: sqlite3.Connection, tmp_path: Path, derived_dirs: DerivedDirs):
    """FastAPI test client with overridden DB and cache folders."""
    derived_dirs.thumbs.mkdir()
    derived_dirs.previews.mkdir()

    scan_manager = ScanManager()
    backup_scheduler = BackupScheduler(tmp_path / "test.db", tmp_path / "db_backups")
    app = create_app()

    # Each request gets its own connection to the test database, as in
    # production; `db` is just another connection to the same file.
    def _test_db() -> Iterator[sqlite3.Connection]:
        yield from open_db(tmp_path / "test.db")

    app.dependency_overrides[get_db] = _test_db
    app.dependency_overrides[get_thumb_dir] = lambda: derived_dirs.thumbs
    app.dependency_overrides[get_preview_dir] = lambda: derived_dirs.previews
    app.dependency_overrides[get_video_dir] = lambda: derived_dirs.videos
    app.dependency_overrides[get_scan_manager] = lambda: scan_manager
    app.dependency_overrides[get_backup_scheduler] = lambda: backup_scheduler

    # base_url drives the Host header; use loopback so TrustedHostMiddleware
    # (which always allows loopback) accepts it.
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def sample_png(tmp_path: Path) -> Path:
    """Create a small 4x3 red PNG with known dimensions."""
    img = Image.new("RGB", (4, 3), color=(255, 0, 0))
    path = tmp_path / "red.png"
    img.save(path, format="PNG")
    return path


@pytest.fixture
def sample_jpeg(tmp_path: Path) -> Path:
    """Create a small 8x6 blue JPEG."""
    img = Image.new("RGB", (8, 6), color=(0, 0, 255))
    path = tmp_path / "blue.jpg"
    img.save(path, format="JPEG")
    return path


@pytest.fixture
def image_dir(tmp_path: Path) -> Path:
    """Create a directory tree with several test images."""
    root = tmp_path / "images"
    root.mkdir()
    sub = root / "sub"
    sub.mkdir()

    Image.new("RGB", (10, 10), "red").save(root / "a.png")
    Image.new("RGB", (20, 15), "green").save(root / "b.jpg")
    Image.new("RGB", (5, 5), "blue").save(sub / "c.png")

    # Non-image file (should be ignored)
    (root / "readme.txt").write_text("not an image")

    return root


@pytest.fixture
def sample_mp4(tmp_path: Path) -> Path:
    """A one-second 64x48 MP4 made with ffmpeg (pair with requires_ffmpeg)."""
    import subprocess

    out = tmp_path / "test.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-f", "lavfi",
            "-i", "color=c=red:s=64x48:d=1",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-y",
            str(out),
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert out.exists(), "Failed to create test MP4"
    return out
