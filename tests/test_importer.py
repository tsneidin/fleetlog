from pathlib import Path
from app.db import get_db
from app.importer import import_drivvo_file

SAMPLE_CSV = Path(
    "/Users/toddneidinger/.gemini/antigravity/brain/74fe9d17-1e33-426c-b525-a26ba87e7537/scratch/drivvo-dados-1532720-2026-11-14.csv"
)


def test_drivvo_import_idempotent(tmp_path: Path):
    if not SAMPLE_CSV.exists():
        return
    db = tmp_path / "test.db"
    dry = import_drivvo_file(SAMPLE_CSV, dry_run=True, db_path=db)
    assert dry.vehicles == 1
    assert dry.refuels == 262
    assert dry.services == 15
    assert dry.service_items == 20
    assert not db.exists()

    s1 = import_drivvo_file(SAMPLE_CSV, dry_run=False, db_path=db)
    assert s1.refuels_skipped == 0

    s2 = import_drivvo_file(SAMPLE_CSV, dry_run=False, db_path=db)
    assert s2.refuels_skipped == 262

    with get_db(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM fuel_logs").fetchone()[0] == 262
        assert conn.execute("SELECT COUNT(*) FROM maintenance_logs").fetchone()[0] == 15
        assert conn.execute("SELECT COUNT(*) FROM maintenance_items").fetchone()[0] == 20
        assert conn.execute("SELECT COUNT(*) FROM fuel_logs WHERE quantity > 0").fetchone()[0] == 262
        assert conn.execute("SELECT COUNT(*) FROM places").fetchone()[0] == 52
