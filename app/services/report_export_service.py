"""Secure PDF/HTML report document rendering, private export storage, and service (Phase 4.13)."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import html
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import uuid
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.logging import get_logger
from app.core.middleware import log_audit_event
from app.models import Application, Project, Report, ReportExport, TestRun, User
from app.schemas.execution_reports import ReportIntelligenceOut
from app.services.evidence_service import sanitize_text_secrets
from app.services.platform_service import ReportService, ensure_writer
from app.services.report_intelligence_service import ReportIntelligenceService

logger = get_logger("report_export")

DEFAULT_EXPORT_ROOT_DIR = Path("storage") / "report_exports"
DEFAULT_MAX_EXPORT_BYTES = 25 * 1024 * 1024  # 25 MiB

MIME_BY_FORMAT = {
    "pdf": "application/pdf",
    "html": "text/html; charset=utf-8",
}
EXT_BY_FORMAT = {
    "pdf": ".pdf",
    "html": ".html",
}


def _fmt_num(val: Any, suffix: str = "") -> str:
    if val is None:
        return "N/A"
    if isinstance(val, float):
        return f"{val:,.2f}{suffix}"
    return f"{val}{suffix}"


def _esc(val: Any) -> str:
    if val is None:
        return "N/A"
    return html.escape(str(val), quote=True)


def _xml_esc(val: Any) -> str:
    if val is None:
        return "N/A"
    return xml_escape(str(val))


def _safe_rel_path(rel_path: str) -> str:
    cleaned = (rel_path or "").replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or ":" in cleaned.split("/")[0]:
        raise ValidationDomainError(code="INVALID_EXPORT_PATH", message="Invalid export artifact path.")
    posix = PurePosixPath(cleaned)
    if any(part in ("..", ".", "") for part in posix.parts):
        raise ValidationDomainError(code="INVALID_EXPORT_PATH", message="Path traversal in export path rejected.")
    return str(posix)


class LocalReportExportStore:
    """Private filesystem store for exported PDF/HTML report artifacts (separate from Evidence)."""

    def __init__(
        self,
        root_dir: Path | str = DEFAULT_EXPORT_ROOT_DIR,
        *,
        max_bytes: int = DEFAULT_MAX_EXPORT_BYTES,
    ) -> None:
        self._root = Path(root_dir).resolve()
        self._max_bytes = max(1024, int(max_bytes))

    @property
    def root_dir(self) -> Path:
        return self._root

    def _resolve_safe(self, rel_path: str) -> Path:
        safe_rel = _safe_rel_path(rel_path)
        candidate = (self._root / safe_rel).resolve()
        if not candidate.is_relative_to(self._root):
            raise ValidationDomainError(code="INVALID_EXPORT_PATH", message="Export path escapes storage root.")
        return candidate

    def save_export(self, report_id: uuid.UUID, export_id: uuid.UUID, fmt: str, data: bytes) -> Tuple[str, int]:
        if fmt not in EXT_BY_FORMAT:
            raise ValidationDomainError(code="INVALID_EXPORT_FORMAT", message=f"Unsupported format '{fmt}'.")
        if len(data) > self._max_bytes:
            raise ValidationDomainError(
                code="EXPORT_TOO_LARGE",
                message=f"Generated export ({len(data)} bytes) exceeds limit ({self._max_bytes} bytes).",
            )

        rel_path = f"{report_id.hex}/export_{export_id.hex}{EXT_BY_FORMAT[fmt]}"
        target = self._resolve_safe(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        tmp_path: Optional[Path] = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".tmp_exp_", dir=str(target.parent))
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(str(tmp_path), str(target))
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return rel_path, len(data)

    def read_export(self, rel_path: str) -> bytes:
        target = self._resolve_safe(rel_path)
        if not target.is_file():
            raise NotFoundError(code="EXPORT_ARTIFACT_NOT_FOUND", message="Export artifact is unavailable.")
        return target.read_bytes()

    def delete_export(self, rel_path: str) -> bool:
        target = self._resolve_safe(rel_path)
        if target.is_file():
            target.unlink()
            return True
        return False

    def artifact_exists(self, rel_path: str) -> bool:
        return self._resolve_safe(rel_path).is_file()

    def get_artifact_size(self, rel_path: str) -> Optional[int]:
        target = self._resolve_safe(rel_path)
        return target.stat().st_size if target.is_file() else None

    def list_artifact_files(self, *, max_files: int = 1000) -> List[str]:
        """List relative paths of non-temporary export files under the storage root."""
        if not self._root.is_dir():
            return []
        found: List[str] = []
        for path in self._root.rglob("*"):
            if not path.is_file() or path.name.startswith(".tmp_exp_"):
                continue
            rel = path.relative_to(self._root).as_posix()
            found.append(rel)
            if len(found) >= max(1, int(max_files)):
                break
        return found


def _build_document_context(
    *,
    report: Report,
    run: Optional[TestRun],
    project: Optional[Project],
    application: Optional[Application],
    intelligence: Optional[ReportIntelligenceOut],
    generated_at: datetime,
) -> Dict[str, Any]:
    app_url = None
    app_name = None
    if application is not None:
        app_name = sanitize_text_secrets(application.application_name)
        app_url = sanitize_text_secrets(application.application_url)
    return {
        "title": f"TestPilot AI Execution Report",
        "report_id": str(report.report_id),
        "test_run_id": str(report.test_run_id),
        "project_name": project.project_name if project is not None else "Unknown Project",
        "application_name": app_name or "N/A",
        "application_url": app_url or "N/A",
        "run_status": run.status if run is not None else "unknown",
        "generated_at": generated_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "intelligence": intelligence,
    }


def render_html_report(ctx: Dict[str, Any]) -> bytes:
    """Render a standalone, responsive, XSS-safe HTML report with zero external JS/CDN deps."""
    intel: Optional[ReportIntelligenceOut] = ctx["intelligence"]
    parts: List[str] = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_esc(ctx['title'])} — {_esc(ctx['report_id'][:8])}</title>",
        "<style>",
        "body{font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:0;padding:24px;color:#1e293b;background:#f8fafc;line-height:1.5}",
        ".container{max-width:1040px;margin:0 auto;background:#fff;padding:28px 32px;border-radius:8px;box-shadow:0 1px 3px rgba(0,0,0,.08)}",
        "h1{margin:0 0 6px;font-size:1.65rem;color:#0f172a} h2{margin:26px 0 10px;font-size:1.15rem;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:6px}",
        ".meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin:14px 0;font-size:.9rem}",
        ".card{background:#f1f5f9;padding:10px 12px;border-radius:6px}.label{color:#64748b;font-size:.75rem;text-transform:uppercase;letter-spacing:.04em}",
        "table{width:100%;border-collapse:collapse;margin:10px 0 16px;font-size:.88rem}",
        "th,td{border:1px solid #e2e8f0;padding:8px 10px;text-align:left;vertical-align:top} th{background:#f8fafc;font-weight:600;color:#334155}",
        ".badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:.75rem;font-weight:600;text-transform:uppercase}",
        ".sev-critical{background:#fee2e2;color:#991b1b}.sev-high{background:#ffedd5;color:#9a3412}.sev-medium{background:#fef3c7;color:#92400e}.sev-low{background:#e0f2fe;color:#075985}",
        ".cls-regression{color:#b91c1c;font-weight:600}.cls-improvement{color:#15803d;font-weight:600}.cls-unchanged{color:#475569}.cls-insufficient_data{color:#94a3b8}",
        ".warn{background:#fffbeb;border-left:4px solid #f59e0b;padding:10px 14px;margin:8px 0;border-radius:4px;font-size:.9rem}",
        "footer{margin-top:28px;font-size:.8rem;color:#64748b;border-top:1px solid #e2e8f0;padding-top:10px}",
        "</style></head><body><div class='container'>",
        f"<h1>{_esc(ctx['title'])}</h1>",
        f"<div class='meta'>",
        f"<div class='card'><div class='label'>Report ID</div><div>{_esc(ctx['report_id'])}</div></div>",
        f"<div class='card'><div class='label'>Project</div><div>{_esc(ctx['project_name'])}</div></div>",
        f"<div class='card'><div class='label'>Test Run ID</div><div>{_esc(ctx['test_run_id'])}</div></div>",
        f"<div class='card'><div class='label'>Status</div><div>{_esc(ctx['run_status'])}</div></div>",
        f"<div class='card'><div class='label'>Target Application</div><div>{_esc(ctx['application_name'])}</div></div>",
        f"<div class='card'><div class='label'>Generated At</div><div>{_esc(ctx['generated_at'])}</div></div>",
        "</div>",
    ]

    if intel is None:
        parts.append(
            "<div class='warn'>No persisted intelligence snapshot is available for this legacy report. "
            "Exported report contains overview metadata only without inventing metrics.</div>"
        )
    else:
        s = intel.execution_summary
        parts.append("<h2>Execution Summary</h2><table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>")
        for label, val in [
            ("Total Workflows", s.total_workflows),
            ("Total Executed Steps", s.total_executed_steps),
            ("Passed Steps", s.passed_steps),
            ("Failed Steps", s.failed_steps),
            ("Skipped Steps", s.skipped_steps),
            ("Error Steps", s.error_steps),
            ("Execution Duration", _fmt_num(s.execution_duration_ms, " ms")),
            ("Total Requests", _fmt_num(s.total_requests)),
            ("Failed Requests", _fmt_num(s.failed_requests)),
            ("Requests / Second", _fmt_num(s.requests_per_second, " req/s")),
            ("Failure Rate", _fmt_num(s.request_failure_rate, "%")),
        ]:
            parts.append(f"<tr><td>{_esc(label)}</td><td>{_esc(val)}</td></tr>")
        parts.append("</tbody></table>")

        parts.append("<h2>Performance Analytics</h2><table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>")
        for label, val in [
            ("Average Response Time", _fmt_num(s.avg_response_time_ms, " ms")),
            ("Median Response Time", _fmt_num(s.median_response_time_ms, " ms")),
            ("P95 Latency", _fmt_num(s.p95_response_time_ms, " ms")),
            ("P99 Latency", _fmt_num(s.p99_response_time_ms, " ms")),
            ("Min Response Time", _fmt_num(s.min_response_time_ms, " ms")),
            ("Max Response Time", _fmt_num(s.max_response_time_ms, " ms")),
        ]:
            parts.append(f"<tr><td>{_esc(label)}</td><td>{_esc(val)}</td></tr>")
        parts.append("</tbody></table>")

        if intel.bottlenecks.items:
            parts.append("<h3>Detected Bottlenecks</h3><table><thead><tr><th>Category</th><th>Severity</th><th>Target</th><th>Measured</th><th>Threshold</th><th>Summary</th></tr></thead><tbody>")
            for b in intel.bottlenecks.items:
                sev_cls = f"sev-{_esc(b.severity)}"
                parts.append(
                    f"<tr><td>{_esc(b.category)}</td>"
                    f"<td><span class='badge {sev_cls}'>{_esc(b.severity)}</span></td>"
                    f"<td>{_esc(b.affected_target)}</td>"
                    f"<td>{_esc(_fmt_num(b.measured_value, ' ' + b.unit))}</td>"
                    f"<td>{_esc(_fmt_num(b.threshold, ' ' + b.unit))}</td>"
                    f"<td>{_esc(b.summary)}</td></tr>"
                )
            parts.append("</tbody></table>")

        if intel.workflows:
            parts.append("<h3>Workflow Analytics</h3><table><thead><tr><th>Workflow</th><th>Steps</th><th>Passed</th><th>Failed</th><th>Avg Duration</th><th>Success Rate</th></tr></thead><tbody>")
            for wf in intel.workflows:
                parts.append(
                    f"<tr><td>{_esc(wf.workflow_id)}</td><td>{_esc(wf.total_steps)}</td>"
                    f"<td>{_esc(wf.passed_steps)}</td><td>{_esc(wf.failed_steps)}</td>"
                    f"<td>{_esc(_fmt_num(wf.avg_execution_duration_ms, ' ms'))}</td>"
                    f"<td>{_esc(_fmt_num(wf.success_rate, '%'))}</td></tr>"
                )
            parts.append("</tbody></table>")

        if intel.comparison is not None:
            cmp = intel.comparison
            parts.append(
                f"<h2>Historical Comparison</h2>"
                f"<p>Baseline Run: <code>{_esc(cmp.baseline_run_id)}</code> vs. Current Run: <code>{_esc(cmp.current_run_id)}</code> "
                f"(Assessment: <strong>{_esc(cmp.summary.overall_assessment)}</strong>)</p>"
                "<table><thead><tr><th>Metric</th><th>Baseline</th><th>Current</th><th>Abs Diff</th><th>% Diff</th><th>Classification</th></tr></thead><tbody>"
            )
            for m in cmp.metrics:
                cls_css = f"cls-{_esc(m.classification)}"
                parts.append(
                    f"<tr><td>{_esc(m.metric_name)}</td>"
                    f"<td>{_esc(_fmt_num(m.baseline_value, ' ' + m.unit) if m.baseline_value is not None else 'N/A')}</td>"
                    f"<td>{_esc(_fmt_num(m.current_value, ' ' + m.unit) if m.current_value is not None else 'N/A')}</td>"
                    f"<td>{_esc(_fmt_num(m.absolute_diff))}</td>"
                    f"<td>{_esc(_fmt_num(m.percentage_diff, '%'))}</td>"
                    f"<td class='{cls_css}'>{_esc(m.classification)}</td></tr>"
                )
            parts.append("</tbody></table>")

        if intel.regressions:
            parts.append("<h2>Regression Findings</h2><table><thead><tr><th>Metric</th><th>Severity</th><th>Baseline</th><th>Current</th><th>Threshold</th><th>Explanation</th></tr></thead><tbody>")
            for rf in intel.regressions:
                sev_cls = f"sev-{_esc(rf.severity)}"
                parts.append(
                    f"<tr><td>{_esc(rf.metric_name)}</td>"
                    f"<td><span class='badge {sev_cls}'>{_esc(rf.severity)}</span></td>"
                    f"<td>{_esc(_fmt_num(rf.baseline_value, ' ' + rf.unit))}</td>"
                    f"<td>{_esc(_fmt_num(rf.current_value, ' ' + rf.unit))}</td>"
                    f"<td>{_esc(_fmt_num(rf.threshold))}</td>"
                    f"<td>{_esc(rf.explanation)}</td></tr>"
                )
            parts.append("</tbody></table>")

        warnings: List[str] = list(intel.data_warnings)
        if s.metrics_unavailable:
            warnings.append(f"Unavailable metrics: {', '.join(s.metrics_unavailable)}")
        if warnings:
            parts.append("<h2>Warnings &amp; Limitations</h2>")
            for w in warnings:
                parts.append(f"<div class='warn'>{_esc(w)}</div>")

    parts.append(f"<footer>Generated by TestPilot AI &bull; {_esc(ctx['generated_at'])} &bull; Report {_esc(ctx['report_id'])}</footer>")
    parts.append("</div></body></html>")
    return "\n".join(parts).encode("utf-8")


def _styled_table(rows: List[List[Any]], col_widths=None) -> Table:
    tbl = Table(rows, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return tbl


def render_pdf_report(ctx: Dict[str, Any]) -> bytes:
    """Render a multi-page technical review PDF using ReportLab with page numbers and timestamps."""
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.65 * inch,
        title=f"TestPilot AI Report {ctx['report_id'][:8]}",
    )
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("TPTitle", parent=styles["Heading1"], fontSize=16, spaceAfter=6, textColor=colors.HexColor("#0f172a"))
    h2 = ParagraphStyle("TPSec", parent=styles["Heading2"], fontSize=11.5, spaceBefore=12, spaceAfter=5, textColor=colors.HexColor("#1e293b"))
    body = ParagraphStyle("TPBody", parent=styles["BodyText"], fontSize=8.5, leading=11)
    cell_style = ParagraphStyle("TPCell", parent=styles["BodyText"], fontSize=7.5, leading=9.5)

    def _p(text: Any) -> Paragraph:
        return Paragraph(_xml_esc(text), cell_style)

    story: List[Any] = [
        Paragraph(_xml_esc(ctx["title"]), h1),
        Spacer(1, 4),
        _styled_table(
            [
                ["Field", "Value", "Field", "Value"],
                [_p("Report ID"), _p(ctx["report_id"]), _p("Status"), _p(ctx["run_status"])],
                [_p("Project"), _p(ctx["project_name"]), _p("Test Run ID"), _p(ctx["test_run_id"])],
                [_p("Application"), _p(ctx["application_name"]), _p("Generated At"), _p(ctx["generated_at"])],
            ],
            col_widths=[1.05 * inch, 2.55 * inch, 1.05 * inch, 2.55 * inch],
        ),
    ]

    intel: Optional[ReportIntelligenceOut] = ctx["intelligence"]
    if intel is None:
        story.append(Paragraph("Warnings & Limitations", h2))
        story.append(
            Paragraph(
                "No persisted intelligence snapshot is available for this legacy report. "
                "Overview metadata is included without fabricating unavailable metrics.",
                body,
            )
        )
    else:
        s = intel.execution_summary
        story.append(Paragraph("Execution Summary", h2))
        story.append(
            _styled_table(
                [
                    ["Metric", "Value", "Metric", "Value"],
                    ["Total Workflows", str(s.total_workflows), "Total Requests", _fmt_num(s.total_requests)],
                    ["Total Steps", str(s.total_executed_steps), "Failed Requests", _fmt_num(s.failed_requests)],
                    ["Passed Steps", str(s.passed_steps), "Requests / Second", _fmt_num(s.requests_per_second, " req/s")],
                    ["Failed Steps", str(s.failed_steps), "Failure Rate", _fmt_num(s.request_failure_rate, "%")],
                    ["Skipped Steps", str(s.skipped_steps), "Duration", _fmt_num(s.execution_duration_ms, " ms")],
                ],
                col_widths=[1.6 * inch, 1.95 * inch, 1.6 * inch, 2.05 * inch],
            )
        )

        story.append(Paragraph("Performance Analytics", h2))
        story.append(
            _styled_table(
                [
                    ["Metric", "Value", "Metric", "Value"],
                    ["Avg Response Time", _fmt_num(s.avg_response_time_ms, " ms"), "P95 Latency", _fmt_num(s.p95_response_time_ms, " ms")],
                    ["Median Response Time", _fmt_num(s.median_response_time_ms, " ms"), "P99 Latency", _fmt_num(s.p99_response_time_ms, " ms")],
                    ["Min Response Time", _fmt_num(s.min_response_time_ms, " ms"), "Max Response Time", _fmt_num(s.max_response_time_ms, " ms")],
                ],
                col_widths=[1.6 * inch, 1.95 * inch, 1.6 * inch, 2.05 * inch],
            )
        )

        if intel.bottlenecks.items:
            story.append(Paragraph("Detected Bottlenecks", h2))
            bn_rows: List[List[Any]] = [["Category", "Severity", "Target", "Measured", "Summary"]]
            for b in intel.bottlenecks.items:
                bn_rows.append([
                    _p(b.category),
                    _p(b.severity),
                    _p(b.affected_target),
                    _p(_fmt_num(b.measured_value, f" {b.unit}")),
                    _p(b.summary),
                ])
            story.append(_styled_table(bn_rows, col_widths=[1.35 * inch, 0.7 * inch, 1.25 * inch, 1.0 * inch, 2.9 * inch]))

        if intel.workflows:
            story.append(Paragraph("Workflow Analytics", h2))
            wf_rows: List[List[Any]] = [["Workflow ID", "Steps", "Passed", "Failed", "Avg Duration", "Success Rate"]]
            for wf in intel.workflows:
                wf_rows.append([
                    _p(wf.workflow_id),
                    str(wf.total_steps),
                    str(wf.passed_steps),
                    str(wf.failed_steps),
                    _fmt_num(wf.avg_execution_duration_ms, " ms"),
                    _fmt_num(wf.success_rate, "%"),
                ])
            story.append(_styled_table(wf_rows, col_widths=[2.4 * inch, 0.7 * inch, 0.7 * inch, 0.7 * inch, 1.4 * inch, 1.3 * inch]))

        if intel.comparison is not None:
            cmp = intel.comparison
            story.append(Paragraph("Historical Comparison", h2))
            story.append(
                Paragraph(
                    f"Baseline: {_xml_esc(cmp.baseline_run_id)} | Current: {_xml_esc(cmp.current_run_id)} | "
                    f"Assessment: {_xml_esc(cmp.summary.overall_assessment)}",
                    body,
                )
            )
            story.append(Spacer(1, 4))
            c_rows: List[List[Any]] = [["Metric", "Baseline", "Current", "Abs Diff", "% Diff", "Classification"]]
            for m in cmp.metrics:
                c_rows.append([
                    _p(m.metric_name),
                    _p(_fmt_num(m.baseline_value, f" {m.unit}") if m.baseline_value is not None else "N/A"),
                    _p(_fmt_num(m.current_value, f" {m.unit}") if m.current_value is not None else "N/A"),
                    _p(_fmt_num(m.absolute_diff)),
                    _p(_fmt_num(m.percentage_diff, "%")),
                    _p(m.classification),
                ])
            story.append(_styled_table(c_rows, col_widths=[1.85 * inch, 1.05 * inch, 1.05 * inch, 0.9 * inch, 0.9 * inch, 1.45 * inch]))

        if intel.regressions:
            story.append(Paragraph("Regression Findings", h2))
            r_rows: List[List[Any]] = [["Metric", "Severity", "Baseline", "Current", "Threshold", "Explanation"]]
            for rf in intel.regressions:
                r_rows.append([
                    _p(rf.metric_name),
                    _p(rf.severity),
                    _p(_fmt_num(rf.baseline_value, f" {rf.unit}")),
                    _p(_fmt_num(rf.current_value, f" {rf.unit}")),
                    _p(_fmt_num(rf.threshold)),
                    _p(rf.explanation),
                ])
            story.append(_styled_table(r_rows, col_widths=[1.35 * inch, 0.65 * inch, 0.9 * inch, 0.9 * inch, 0.75 * inch, 2.65 * inch]))

        warnings = list(intel.data_warnings)
        if s.metrics_unavailable:
            warnings.append(f"Unavailable metrics: {', '.join(s.metrics_unavailable)}")
        if warnings:
            story.append(Paragraph("Warnings & Limitations", h2))
            for w in warnings:
                story.append(Paragraph(f"- {_xml_esc(w)}", body))

    def _draw_footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(0.6 * inch, 0.4 * inch, f"TestPilot AI Report {ctx['report_id'][:8]} | {ctx['generated_at']}")
        canvas.drawRightString(letter[0] - 0.6 * inch, 0.4 * inch, f"Page {doc_obj.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buf.getvalue()


class ReportExportService:
    """Coordinates idempotent report export requests, worker rendering, and authorized downloads."""

    @staticmethod
    def get_by_report_and_format(db: Session, report_id: uuid.UUID, export_format: str) -> Optional[ReportExport]:
        stmt = select(ReportExport).where(
            ReportExport.report_id == report_id,
            ReportExport.export_format == export_format,
        )
        return db.execute(stmt).scalar_one_or_none()

    @staticmethod
    def list_by_report_or_403(db: Session, report_id: uuid.UUID, current_user: User) -> List[ReportExport]:
        ReportService.get_report_or_403(db, report_id, current_user)
        stmt = (
            select(ReportExport)
            .where(ReportExport.report_id == report_id)
            .order_by(ReportExport.created_at.desc())
        )
        return list(db.execute(stmt).scalars().all())

    @staticmethod
    def get_export_for_download(
        db: Session,
        report_id: uuid.UUID,
        export_id: uuid.UUID,
        current_user: User,
    ) -> ReportExport:
        """Enforce report ownership and prevent cross-report / cross-project IDOR leakage."""
        ReportService.get_report_or_403(db, report_id, current_user)
        exp = db.get(ReportExport, export_id)
        if exp is None or exp.report_id != report_id:
            raise NotFoundError(code="EXPORT_NOT_FOUND", message="The requested report export does not exist.")
        if exp.status != "completed" or not exp.storage_path:
            raise NotFoundError(code="EXPORT_NOT_READY", message="The requested report export is not ready for download.")
        return exp

    @staticmethod
    def request_export(
        db: Session,
        report_id: uuid.UUID,
        export_format: str,
        current_user: User,
    ) -> Tuple[ReportExport, bool]:
        """Create or reuse an export record idempotently. Returns (export_record, created_new)."""
        ensure_writer(current_user)
        ReportService.get_report_or_403(db, report_id, current_user)
        fmt = export_format.strip().lower()
        if fmt not in MIME_BY_FORMAT:
            raise ValidationDomainError(code="INVALID_EXPORT_FORMAT", message=f"Unsupported export format '{fmt}'.")

        existing = ReportExportService.get_by_report_and_format(db, report_id, fmt)
        if existing is not None:
            if existing.status in ("completed", "queued", "running"):
                return existing, False
            # Allow clean retry/regeneration for failed, expired, or deleted exports without duplicates
            existing.status = "queued"
            existing.error_category = None
            existing.storage_path = None
            existing.mime_type = None
            existing.file_size_bytes = None
            existing.completed_at = None
            existing.expired_at = None
            db.commit()
            db.refresh(existing)
            return existing, True

        exp = ReportExport(
            report_id=report_id,
            export_format=fmt,
            status="queued",
        )
        db.add(exp)
        db.commit()
        db.refresh(exp)
        return exp, True

    @staticmethod
    def execute_export(
        db: Session,
        *,
        export_id: uuid.UUID,
        export_store: LocalReportExportStore,
    ) -> ReportExport:
        """Render and store an export artifact from persisted Report + intelligence snapshot ONLY."""
        exp = db.get(ReportExport, export_id)
        if exp is None:
            raise NotFoundError(code="EXPORT_NOT_FOUND", message="Report export record not found.")
        if exp.status == "completed" and exp.storage_path:
            return exp

        exp.status = "running"
        db.flush()

        rel_path: Optional[str] = None
        try:
            report = db.get(Report, exp.report_id)
            if report is None:
                raise NotFoundError(code="REPORT_NOT_FOUND", message="Associated report not found.")
            run = db.get(TestRun, report.test_run_id)
            project = db.get(Project, run.project_id) if run is not None else None
            application = db.get(Application, project.application_id) if (project and project.application_id) else None

            # Read ONLY persisted intelligence snapshot — never recalculate historical analytics
            intelligence: Optional[ReportIntelligenceOut] = None
            if report.intelligence_snapshot is not None:
                intelligence = ReportIntelligenceService.load_persisted_snapshot(report)

            now = datetime.now(timezone.utc)
            ctx = _build_document_context(
                report=report,
                run=run,
                project=project,
                application=application,
                intelligence=intelligence,
                generated_at=now,
            )

            if exp.export_format == "html":
                raw_bytes = render_html_report(ctx)
            elif exp.export_format == "pdf":
                raw_bytes = render_pdf_report(ctx)
            else:
                raise ValidationDomainError(code="INVALID_EXPORT_FORMAT", message=f"Unsupported format '{exp.export_format}'.")

            rel_path, byte_size = export_store.save_export(report.report_id, exp.export_id, exp.export_format, raw_bytes)
            exp.storage_path = rel_path
            exp.mime_type = MIME_BY_FORMAT[exp.export_format]
            exp.file_size_bytes = byte_size
            exp.status = "completed"
            exp.error_category = None
            exp.completed_at = now
            db.commit()
            db.refresh(exp)
            return exp
        except Exception as exc:
            db.rollback()
            if rel_path is not None:
                try:
                    export_store.delete_export(rel_path)
                except Exception:
                    pass
            fresh = db.get(ReportExport, export_id)
            if fresh is not None:
                fresh.status = "failed"
                fresh.error_category = getattr(exc, "code", None) or type(exc).__name__
                fresh.completed_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(fresh)
            logger.error("report_export_failed", export_id=str(export_id), error_type=type(exc).__name__)
            raise

    @staticmethod
    def delete_export(
        db: Session,
        *,
        report_id: uuid.UUID,
        export_id: uuid.UUID,
        current_user: User,
        export_store: LocalReportExportStore,
    ) -> Dict[str, Any]:
        """
        Safely delete a report export using a two-phase strategy (DB first, then artifact).

        Prevents active exports from being deleted, validates storage path containment, and
        is idempotent on already-deleted exports. Original Reports and Evidence are untouched.
        """
        ensure_writer(current_user)
        ReportService.get_report_or_403(db, report_id, current_user)
        exp = db.get(ReportExport, export_id)
        if exp is None or exp.report_id != report_id:
            raise NotFoundError(code="EXPORT_NOT_FOUND", message="The requested report export does not exist.")
        if exp.status in ("queued", "running"):
            raise ConflictError(
                code="EXPORT_ACTIVE",
                message=f"Cannot delete an export currently in state '{exp.status}'.",
            )
        if exp.status == "deleted":
            return {
                "export_id": exp.export_id,
                "report_id": exp.report_id,
                "status": "deleted",
                "deleted": True,
                "artifact_deleted": False,
                "artifact_existed": False,
                "orphan_pending_cleanup": False,
            }

        old_path = exp.storage_path
        if old_path:
            # Validate containment BEFORE committing DB state change
            export_store._resolve_safe(old_path)

        exp.status = "deleted"
        exp.storage_path = None
        exp.completed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(exp)

        artifact_existed = False
        artifact_deleted = False
        orphan_pending = False
        if old_path:
            try:
                artifact_existed = export_store.artifact_exists(old_path)
                if artifact_existed:
                    artifact_deleted = export_store.delete_export(old_path)
            except Exception as exc:
                orphan_pending = True
                logger.warning(
                    "report_export_orphan_delete_failed",
                    export_id=str(export_id),
                    error_type=type(exc).__name__,
                )

        log_audit_event(
            "REPORT_EXPORT_DELETE",
            actor_id=str(current_user.user_id),
            resource_type="report_export",
            resource_id=str(export_id),
            outcome="partial" if orphan_pending else "success",
            metadata={"report_id": str(report_id), "orphan_pending_cleanup": orphan_pending},
        )
        return {
            "export_id": exp.export_id,
            "report_id": exp.report_id,
            "status": exp.status,
            "deleted": True,
            "artifact_deleted": artifact_deleted,
            "artifact_existed": artifact_existed,
            "orphan_pending_cleanup": orphan_pending,
        }


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class ExportReconciliationSummary:
    """Structured outcome returned by ReportExportLifecycleService.run_cleanup_and_reconciliation."""

    enabled: bool
    dry_run: bool
    retention_days: int
    batch_size: int
    skipped_reason: Optional[str] = None
    inspected_count: int = 0
    expired_count: int = 0
    deleted_artifacts_count: int = 0
    orphaned_artifacts_found: List[str] = field(default_factory=list)
    missing_artifact_export_ids: List[str] = field(default_factory=list)
    size_mismatch_export_ids: List[str] = field(default_factory=list)
    invalid_path_export_ids: List[str] = field(default_factory=list)
    unsupported_format_export_ids: List[str] = field(default_factory=list)
    stale_queued_export_ids: List[str] = field(default_factory=list)
    stale_running_export_ids: List[str] = field(default_factory=list)
    active_exports_protected_count: int = 0
    failed_operations: List[Dict[str, str]] = field(default_factory=list)


class ReportExportLifecycleService:
    """Bounded retention cleanup and storage integrity reconciliation for report exports (Phase 4.14)."""

    @staticmethod
    def run_cleanup_and_reconciliation(
        db: Session,
        *,
        export_store: LocalReportExportStore,
        retention_days: Optional[int] = None,
        batch_size: Optional[int] = None,
        dry_run: bool = False,
        enabled: Optional[bool] = None,
        queued_grace_seconds: float = 300.0,
        running_grace_seconds: float = 900.0,
        now: Optional[datetime] = None,
        actor_id: str = "system:export_reconciler",
    ) -> ExportReconciliationSummary:
        settings = get_settings()
        is_enabled = settings.report_export_cleanup_enabled if enabled is None else bool(enabled)
        eff_retention = int(settings.report_export_retention_days if retention_days is None else retention_days)
        eff_batch = max(1, min(int(settings.report_export_cleanup_batch_size if batch_size is None else batch_size), 1000))

        if not is_enabled:
            return ExportReconciliationSummary(
                enabled=False,
                dry_run=dry_run,
                retention_days=eff_retention,
                batch_size=eff_batch,
                skipped_reason="cleanup_disabled",
            )

        current_time = _ensure_utc(now) or datetime.now(timezone.utc)
        cutoff = current_time - timedelta(days=eff_retention) if eff_retention > 0 else current_time

        stmt = (
            select(ReportExport)
            .order_by(ReportExport.created_at.asc(), ReportExport.export_id.asc())
            .limit(eff_batch)
        )
        exports = list(db.execute(stmt).scalars().all())
        known_paths = {e.storage_path for e in exports if e.storage_path}

        inspected = 0
        expired_count = 0
        deleted_artifacts = 0
        missing_ids: List[str] = []
        mismatch_ids: List[str] = []
        invalid_path_ids: List[str] = []
        unsupported_ids: List[str] = []
        stale_queued_ids: List[str] = []
        stale_running_ids: List[str] = []
        protected_active = 0
        failures: List[Dict[str, str]] = []

        for exp in exports:
            inspected += 1
            eid = str(exp.export_id)
            try:
                if exp.export_format not in MIME_BY_FORMAT:
                    unsupported_ids.append(eid)
                    continue

                if exp.status == "queued":
                    age_s = (current_time - (_ensure_utc(exp.created_at) or current_time)).total_seconds()
                    if age_s >= queued_grace_seconds:
                        stale_queued_ids.append(eid)
                        if not dry_run:
                            exp.status = "failed"
                            exp.error_category = "stale_queued"
                            exp.completed_at = current_time
                            db.commit()
                    else:
                        protected_active += 1
                    continue

                if exp.status == "running":
                    age_s = (current_time - (_ensure_utc(exp.created_at) or current_time)).total_seconds()
                    if age_s >= running_grace_seconds:
                        stale_running_ids.append(eid)
                        if not dry_run:
                            exp.status = "failed"
                            exp.error_category = "stale_running"
                            exp.completed_at = current_time
                            db.commit()
                    else:
                        protected_active += 1
                    continue

                if exp.status == "deleted":
                    continue

                # Integrity checks for completed exports
                if exp.status == "completed":
                    if exp.mime_type and exp.mime_type != MIME_BY_FORMAT.get(exp.export_format):
                        unsupported_ids.append(eid)
                    if not exp.storage_path:
                        missing_ids.append(eid)
                    else:
                        try:
                            actual_size = export_store.get_artifact_size(exp.storage_path)
                        except ValidationDomainError:
                            invalid_path_ids.append(eid)
                            continue
                        if actual_size is None:
                            missing_ids.append(eid)
                        elif exp.file_size_bytes is not None and actual_size != exp.file_size_bytes:
                            mismatch_ids.append(eid)

                # Retention expiration for completed / failed exports
                ref_ts = _ensure_utc(exp.completed_at) or _ensure_utc(exp.created_at) or current_time
                if exp.status in ("completed", "failed") and eff_retention > 0 and ref_ts <= cutoff:
                    expired_count += 1
                    if not dry_run:
                        old_path = exp.storage_path
                        exp.status = "expired"
                        exp.expired_at = current_time
                        exp.storage_path = None
                        db.commit()
                        if old_path:
                            try:
                                if export_store.delete_export(old_path):
                                    deleted_artifacts += 1
                            except Exception as fs_exc:
                                failures.append({"export_id": eid, "error_type": type(fs_exc).__name__})
            except Exception as exc:
                db.rollback()
                failures.append({"export_id": eid, "error_type": type(exc).__name__})

        # Orphan artifact detection (files present on disk with no DB record in known_paths)
        all_files = export_store.list_artifact_files(max_files=eff_batch * 5)
        orphans = [rel for rel in all_files if rel not in known_paths]

        log_audit_event(
            "REPORT_EXPORT_RECONCILED",
            actor_id=actor_id,
            resource_type="report_export",
            resource_id="batch",
            outcome="partial" if failures else "success",
            metadata={
                "dry_run": dry_run,
                "inspected": inspected,
                "expired": expired_count,
                "orphans": len(orphans),
                "missing": len(missing_ids),
                "failures": len(failures),
            },
        )
        return ExportReconciliationSummary(
            enabled=True,
            dry_run=dry_run,
            retention_days=eff_retention,
            batch_size=eff_batch,
            inspected_count=inspected,
            expired_count=expired_count,
            deleted_artifacts_count=deleted_artifacts,
            orphaned_artifacts_found=orphans,
            missing_artifact_export_ids=missing_ids,
            size_mismatch_export_ids=mismatch_ids,
            invalid_path_export_ids=invalid_path_ids,
            unsupported_format_export_ids=unsupported_ids,
            stale_queued_export_ids=stale_queued_ids,
            stale_running_export_ids=stale_running_ids,
            active_exports_protected_count=protected_active,
            failed_operations=failures,
        )
