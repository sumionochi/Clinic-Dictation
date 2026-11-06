import sqlite3

import clinic_eval.fixtures as fixtures


def test_pcm_from_app_closes_read_only_database(monkeypatch, tmp_path) -> None:
    app_data = tmp_path / "app data"
    audio_dir = app_data / "audio"
    audio_dir.mkdir(parents=True)
    db = app_data / "clinic.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE recordings (id TEXT, session_id TEXT, started_at TEXT)")
    conn.execute("INSERT INTO recordings VALUES (?, ?, ?)", ("rec-1", "session-1", "2026-01-01"))
    conn.commit()
    conn.close()
    (audio_dir / "rec-1.pcm").write_bytes(b"pcm")
    monkeypatch.setattr(fixtures, "APP_DATA_DIR", app_data)

    assert fixtures.pcm_from_app("session-1") == b"pcm"
    db.unlink()
