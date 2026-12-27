"""Persistence for generated reports."""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcptube.report import Report

logger = logging.getLogger(__name__)

REPORT_KINDS = ("single", "cross-video", "synthesis")
_REPORT_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def report_to_dict(report: Report) -> dict[str, Any]:
    """Serialize a Report dataclass into JSON-compatible data."""
    return {
        "title": report.title,
        "summary": report.summary,
        "sections": [
            {
                "heading": section.heading,
                "content": section.content,
                "frames": [
                    {
                        "video_id": frame.video_id,
                        "timestamp": frame.timestamp,
                        "reason": frame.reason,
                        "path": str(frame.path) if frame.path else None,
                    }
                    for frame in section.frames
                ],
            }
            for section in report.sections
        ],
        "key_takeaways": list(report.key_takeaways),
        "takeaways_heading": report.takeaways_heading,
    }


class ReportStore:
    """Stores generated reports as JSON files in the data directory."""

    def __init__(self, reports_dir: str | Path | None = None) -> None:
        if reports_dir is None:
            from mcptube.config import settings

            reports_dir = settings.data_dir / "reports"
        self._dir = Path(reports_dir).expanduser()

    @property
    def directory(self) -> Path:
        return self._dir

    def save(
        self,
        *,
        kind: str,
        report: Report,
        query: str = "",
        source_video_ids: list[str] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist a generated report and return the stored payload."""
        if kind not in REPORT_KINDS:
            raise ValueError(f"Unsupported report kind: {kind}")

        self._dir.mkdir(parents=True, exist_ok=True)
        created_at = datetime.now(UTC)
        report_id = f"{created_at.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
        payload: dict[str, Any] = {
            "id": report_id,
            "kind": kind,
            "title": report.title,
            "summary": report.summary,
            "query": query or "",
            "source_video_ids": list(source_video_ids or []),
            "tags": list(tags or []),
            "created_at": created_at.isoformat(),
            "sections_count": len(report.sections),
            "report": report_to_dict(report),
        }
        target = self._dir / f"{report_id}.json"
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(target)
        logger.info("Saved report %s (%s)", report_id, kind)
        return payload

    def list_reports(self) -> list[dict[str, Any]]:
        """List stored report summaries, newest first."""
        if not self._dir.exists():
            return []
        reports: list[dict[str, Any]] = []
        for path in self._dir.glob("*.json"):
            payload = self._read(path)
            if payload is None:
                continue
            reports.append(self._summary(payload))
        reports.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return reports

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        """Return a full stored report by ID, or None when missing."""
        if not self._is_valid_id(report_id):
            return None
        path = self._dir / f"{report_id}.json"
        if not path.is_file():
            return None
        return self._read(path)

    def delete_report(self, report_id: str) -> bool:
        """Delete a stored report. Returns whether a file was removed."""
        if not self._is_valid_id(report_id):
            return False
        path = self._dir / f"{report_id}.json"
        if not path.is_file():
            return False
        path.unlink()
        logger.info("Deleted report %s", report_id)
        return True

    @staticmethod
    def _is_valid_id(report_id: str) -> bool:
        return bool(report_id and _REPORT_ID_RE.fullmatch(report_id))

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Failed to read report %s: %s", path, exc)
            return None

    @staticmethod
    def _summary(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": payload.get("id", ""),
            "kind": payload.get("kind", ""),
            "title": payload.get("title", ""),
            "summary": payload.get("summary", ""),
            "query": payload.get("query", ""),
            "source_video_ids": payload.get("source_video_ids", []),
            "tags": payload.get("tags", []),
            "created_at": payload.get("created_at", ""),
            "sections_count": payload.get("sections_count", 0),
        }
