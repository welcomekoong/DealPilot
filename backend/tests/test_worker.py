from __future__ import annotations

from pathlib import Path

from sqlmodel import Session, SQLModel

from app.config import Settings
from app.db import create_db_engine
from app.domain.models import WorkerHeartbeat
from app.worker import SingleDbWorker


def test_single_worker_run_once_updates_heartbeat(tmp_path: Path) -> None:
    db_path = tmp_path / "worker_test.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        provider_mode="mock",
        database_url=f"sqlite:///{db_path.as_posix()}",
        trend_inbox_dir="",
    )
    engine = create_db_engine(cfg)
    SQLModel.metadata.create_all(engine)

    worker = SingleDbWorker(settings=cfg, engine=engine)
    result = worker.run_once(force_trend_scan=True)
    assert result["worker_name"] == "primary"
    assert result["trend_scanned"] is True
    assert result["trend_items_seen"] == 0

    with Session(engine) as session:
        hb = session.get(WorkerHeartbeat, "primary")
        assert hb is not None
        assert hb.status == "RUNNING"
        assert hb.last_trend_scan_at is not None

    engine.dispose()
