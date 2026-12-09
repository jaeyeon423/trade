"""Persistence layer for sanitized daily trading reports (local disk + Private Vercel Blob)."""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from app.config import Settings
from app.experiment.models import PublishedReportSnapshot

logger = logging.getLogger(__name__)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_REPORT_DIR = Path(__file__).resolve().parents[3] / "experiments" / "mock-30d"


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class ReportBlobStore:
    """Publishes and retrieves sanitized daily report snapshots via Private Vercel Blob."""

    def __init__(
        self,
        settings: Settings,
        *,
        local_dir: Path | None = None,
        cloud_enabled: bool = True,
    ) -> None:
        self.settings = settings
        self.local_dir = local_dir or DEFAULT_REPORT_DIR
        self._cloud_enabled = cloud_enabled

    def _resolve_blob_token(self) -> str:
        return self.settings.blob_read_write_token.get_secret_value()

    @property
    def is_cloud_configured(self) -> bool:
        if not self._cloud_enabled:
            return False
        return bool(self._resolve_blob_token() or self.settings.blob_store_id)

    def _configure_blob_env(self) -> None:
        token = self._resolve_blob_token()
        if token:
            os.environ["BLOB_READ_WRITE_TOKEN"] = token
        if self.settings.blob_store_id:
            os.environ["BLOB_STORE_ID"] = self.settings.blob_store_id

    @property
    def latest_local_path(self) -> Path:
        return self.local_dir / "public_report.json"

    def dated_local_path(self, report_date: str) -> Path:
        if not DATE_RE.fullmatch(report_date):
            raise ValueError(f"Invalid report_date format: {report_date}")
        return self.local_dir / "snapshots" / f"{report_date}.json"

    async def publish_snapshot(self, snapshot: PublishedReportSnapshot) -> dict[str, Any]:
        """Save snapshot to disk and upload to Private Vercel Blob when configured."""
        if not DATE_RE.fullmatch(snapshot.report_date):
            raise ValueError(f"Invalid report_date format: {snapshot.report_date}")

        payload_bytes = snapshot.model_dump_json(indent=2).encode("utf-8")
        try:
            _atomic_write_bytes(self.latest_local_path, payload_bytes)
            _atomic_write_bytes(self.dated_local_path(snapshot.report_date), payload_bytes)
            local_saved = True
        except OSError as exc:
            logger.warning("Failed writing local snapshot: %s", exc)
            local_saved = False

        if not self.is_cloud_configured:
            return {"local_saved": local_saved, "cloud_synced": False, "error": None}

        self._configure_blob_env()
        try:
            from vercel import blob

            for pathname in (
                "reports/latest.json",
                f"reports/by-date/{snapshot.report_date}.json",
            ):
                await blob.put_blob(
                    pathname,
                    payload_bytes,
                    access="private",
                    content_type="application/json",
                    add_random_suffix=False,
                    allow_overwrite=True,
                    cache_control_max_age=0,
                )
            return {"local_saved": local_saved, "cloud_synced": True, "error": None}
        except Exception as exc:
            logger.warning("Failed syncing report snapshot to Vercel Blob: %s", exc)
            return {"local_saved": local_saved, "cloud_synced": False, "error": str(exc)}

    async def load_snapshot(
        self, report_date: str | None = None
    ) -> PublishedReportSnapshot | None:
        """Load snapshot from Private Vercel Blob first, falling back to local disk."""
        if report_date is not None and not DATE_RE.fullmatch(report_date):
            raise ValueError(f"Invalid report_date format: {report_date}")

        if self.is_cloud_configured:
            self._configure_blob_env()
            try:
                from vercel import blob

                pathname = (
                    f"reports/by-date/{report_date}.json"
                    if report_date is not None
                    else "reports/latest.json"
                )
                result = await blob.get_blob(pathname, access="private")
                snap = PublishedReportSnapshot.model_validate_json(
                    result.body.decode("utf-8")
                )
                return snap.model_copy(update={"source": "vercel_blob"})
            except Exception as exc:
                logger.info("Vercel Blob report fetch unavailable (%s); trying local fallback", exc)

        target_path = (
            self.dated_local_path(report_date)
            if report_date is not None
            else self.latest_local_path
        )
        if target_path.exists():
            snap = PublishedReportSnapshot.model_validate_json(
                target_path.read_text(encoding="utf-8")
            )
            return snap.model_copy(update={"source": "local_disk"})
        return None
