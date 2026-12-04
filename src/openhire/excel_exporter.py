"""Excel export for the OpenHire Discovery SQLite registry.

The database is the source of truth; this module only renders the current
registry and search-run history into a workbook. The worksheet names, column
names, and column order follow ``masterplan.md`` Section 11 exactly.

The exporter deliberately keeps all four worksheets in one workbook:

* ``Relevant Jobs`` - the jobs at or above the configured export category.
* ``Companies Discovered`` - the persistent board registry.
* ``Search Log`` - execution history from ``search_runs``.
* ``Extraction Issues`` - failed boards, missing descriptions, and failed or
  unresolved application-link checks.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .database import Database
from .models import (
    ApplicationLinkStatus,
    BoardStatus,
    MatchCategory,
    NormalizedJob,
    SearchProfile,
    SearchRun,
)

UTC = timezone.utc

RELEVANT_JOBS_SHEET = "Relevant Jobs"
COMPANIES_DISCOVERED_SHEET = "Companies Discovered"
SEARCH_LOG_SHEET = "Search Log"
EXTRACTION_ISSUES_SHEET = "Extraction Issues"

#: Exact Section 11.1 column order. Do not reorder or rename these entries.
RELEVANT_JOBS_HEADERS: tuple[str, ...] = (
    "Company Name",
    "Company Website",
    "ATS Platform",
    "Job Title",
    "Job Location",
    "Work Mode",
    "Employment Type",
    "Job Summary",
    "Full Job Description",
    "Required Skills",
    "Job Posting URL",
    "Application URL",
    "Application Link Status",
    "Job Status",
    "Date Posted",
    "Date Discovered",
    "Last Verified",
    "Match Score",
    "Match Category",
    "Match Reason",
)

#: Exact Section 11.2 column order.
COMPANIES_DISCOVERED_HEADERS: tuple[str, ...] = (
    "Company Name",
    "Official Website",
    "ATS Platform",
    "Board Identifier",
    "Board URL",
    "Discovery Source",
    "First Discovered",
    "Last Validated",
    "Last Polled",
    "Board Status",
    "Relevant Job Count",
)

#: Exact Section 11.3 column order.
SEARCH_LOG_HEADERS: tuple[str, ...] = (
    "Run ID",
    "Search Type",
    "Search Profile",
    "Discovery Source",
    "ATS Platform",
    "Candidate Boards",
    "Validated Boards",
    "Boards Polled",
    "Jobs Retrieved",
    "New Jobs",
    "Relevant Jobs",
    "Execution Duration",
    "Status",
)

#: Exact Section 11.4 column order.
EXTRACTION_ISSUES_HEADERS: tuple[str, ...] = (
    "Company",
    "ATS Platform",
    "Job Title",
    "Job Posting URL",
    "Failure Stage",
    "Error Type",
    "Error Description",
    "Verification Status",
)

DEFAULT_FILENAME_PATTERN = "OpenHire_{role}_{location}_{date}.xlsx"

#: Categories ordered from strongest to weakest for sorting and filtering.
_CATEGORY_RANK: dict[MatchCategory, int] = {
    MatchCategory.STRONG_MATCH: 3,
    MatchCategory.POSSIBLE_MATCH: 2,
    MatchCategory.WEAK_MATCH: 1,
    MatchCategory.NOT_RELEVANT: 0,
}

#: Board statuses that represent a failed discovery/validation/polling state.
_FAILED_BOARD_STATUSES: frozenset[BoardStatus] = frozenset(
    {
        BoardStatus.INVALID,
        BoardStatus.UNSUPPORTED,
        BoardStatus.TEMPORARILY_UNAVAILABLE,
        BoardStatus.RATE_LIMITED,
    }
)

#: Application-link statuses that should be surfaced as extraction issues.
_FAILED_APPLICATION_STATUSES: frozenset[ApplicationLinkStatus] = frozenset(
    {
        ApplicationLinkStatus.UNRESOLVED,
        ApplicationLinkStatus.UNAVAILABLE,
        ApplicationLinkStatus.RATE_LIMITED,
        ApplicationLinkStatus.INCONCLUSIVE,
    }
)

_DATE_FORMAT = "yyyy-mm-dd hh:mm:ss"
_HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
_LINK_FONT = Font(color="0563C1", underline="single")
_TOP_ALIGNMENT = Alignment(vertical="top")
_WRAP_TOP_ALIGNMENT = Alignment(vertical="top", wrap_text=True)

# openpyxl refuses control characters that are invalid in XML 1.0.
_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_CELL_LENGTH = 32_767

_WIDTHS: dict[str, tuple[int, ...]] = {
    RELEVANT_JOBS_SHEET: (
        24, 28, 13, 30, 24, 14, 16, 38, 60, 34, 40, 40, 22, 14, 20, 20, 20, 12, 16, 55,
    ),
    COMPANIES_DISCOVERED_SHEET: (26, 30, 13, 22, 38, 22, 20, 20, 20, 22, 18),
    SEARCH_LOG_SHEET: (9, 16, 50, 22, 22, 16, 16, 14, 14, 12, 14, 18, 20),
    EXTRACTION_ISSUES_SHEET: (26, 13, 32, 42, 20, 24, 55, 22),
}


def _coerce_category(value: MatchCategory | str | None) -> MatchCategory | None:
    if value is None:
        return None
    if isinstance(value, MatchCategory):
        return value
    try:
        return MatchCategory(str(value))
    except ValueError:
        return None


def _coerce_application_status(
    value: ApplicationLinkStatus | str | None,
) -> ApplicationLinkStatus | None:
    if value is None:
        return None
    if isinstance(value, ApplicationLinkStatus):
        return value
    try:
        return ApplicationLinkStatus(str(value))
    except ValueError:
        return None


def _status_text(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _clean_text(value: Any) -> Any:
    """Remove XML-illegal characters and enforce the Excel cell limit."""

    if not isinstance(value, str):
        return value
    cleaned = _ILLEGAL_XML_RE.sub("", value)
    if len(cleaned) > _MAX_CELL_LENGTH:
        cleaned = cleaned[: _MAX_CELL_LENGTH - 3] + "..."
    return cleaned


def _excel_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _format_duration(run: SearchRun) -> str:
    started = run.started_at
    completed = run.completed_at
    if started is None or completed is None:
        return ""
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=UTC)
    return f"{max(0.0, (completed - started).total_seconds()):.2f}s"


def _profile_text(profile: SearchProfile | Mapping[str, Any] | None) -> str:
    if profile is None:
        return ""
    if isinstance(profile, SearchProfile):
        payload: Any = profile.model_dump(mode="json")
    elif isinstance(profile, Mapping):
        payload = dict(profile)
    else:  # pragma: no cover - defensive for malformed persisted data
        payload = profile
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)
    except TypeError:  # pragma: no cover - only malformed legacy payloads
        return str(payload)


def _sanitize_component(value: str | None, fallback: str) -> str:
    text = re.sub(r"\s+", "_", (value or "").strip())
    text = _FILENAME_UNSAFE_RE.sub("_", text)
    text = text.strip("._-")
    return text or fallback


def _profile_filename_parts(
    profile: SearchProfile | None,
) -> tuple[str, str]:
    if profile is None:
        return "All", "All"
    role = _sanitize_component(profile.role, "All")
    raw_location = ", ".join(
        location.strip() for location in profile.locations if location.strip()
    )
    location = _sanitize_component(raw_location, "All")
    return role, location


def default_filename(
    profile: SearchProfile | None,
    *,
    pattern: str = DEFAULT_FILENAME_PATTERN,
    today: datetime | None = None,
) -> str:
    """Build the Section 11.5 style output filename without touching disk."""

    role, location = _profile_filename_parts(profile)
    date_text = (today or datetime.now(UTC)).date().isoformat()
    try:
        name = pattern.format(role=role, location=location, date=date_text)
    except (KeyError, IndexError, ValueError):
        name = DEFAULT_FILENAME_PATTERN.format(
            role=role, location=location, date=date_text
        )
    return Path(name).name if Path(name).suffix else f"{name}.xlsx"


class ExcelExporter:
    """Render the SQLite registry into the V1 four-sheet workbook."""

    def __init__(
        self,
        database: Database,
        *,
        minimum_category: MatchCategory | str = MatchCategory.POSSIBLE_MATCH,
        output_dir: str | Path = "output",
        filename_pattern: str = DEFAULT_FILENAME_PATTERN,
    ) -> None:
        self.database = database
        category = _coerce_category(minimum_category)
        if category is None:
            raise ValueError(f"Unknown match category: {minimum_category!r}")
        self.minimum_category = category
        self.minimum_rank = _CATEGORY_RANK[category]
        self.output_dir = Path(output_dir)
        self.filename_pattern = filename_pattern or DEFAULT_FILENAME_PATTERN

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def resolve_output_path(
        self,
        output_path: str | Path | None = None,
        *,
        profile: SearchProfile | None = None,
        today: datetime | None = None,
    ) -> Path:
        """Resolve an explicit path or generate ``output/OpenHire_...xlsx``."""

        filename = default_filename(
            profile, pattern=self.filename_pattern, today=today
        )
        if output_path is None:
            return self.output_dir / filename

        path = Path(output_path).expanduser()
        if path.exists() and path.is_dir():
            return path / filename
        if path.suffix == "":
            return path / filename
        return path

    def export(
        self,
        *,
        profile: SearchProfile | None = None,
        output_path: str | Path | None = None,
        platforms: Iterable[str] | None = None,
        today: datetime | None = None,
        _board_map: Mapping[int, Any] | None = None,
        _jobs: Sequence[NormalizedJob] | None = None,
    ) -> Path:
        """Generate the workbook and return the written path."""

        platform_filter = (
            {platform.lower() for platform in platforms} if platforms else None
        )
        board_map = (
            dict(_board_map)
            if _board_map is not None
            else self._load_boards(platform_filter)
        )
        if _jobs is not None:
            jobs = list(_jobs)
        else:
            jobs = [
                job
                for job in self.database.list_jobs(include_raw_data=False)
                if job.company_board_id in board_map
            ]
        runs = self.database.list_search_runs()
        relevant_jobs = self._select_relevant_jobs(jobs)

        workbook = Workbook()
        relevant_sheet = workbook.active
        relevant_sheet.title = RELEVANT_JOBS_SHEET
        companies_sheet = workbook.create_sheet(COMPANIES_DISCOVERED_SHEET)
        search_log_sheet = workbook.create_sheet(SEARCH_LOG_SHEET)
        issues_sheet = workbook.create_sheet(EXTRACTION_ISSUES_SHEET)

        relevant_count = Counter(
            job.company_board_id for job in relevant_jobs
        )
        self._write_relevant_jobs(relevant_sheet, relevant_jobs, board_map)
        self._write_companies(
            companies_sheet,
            board_map.values(),
            relevant_count,
        )
        self._write_search_log(search_log_sheet, runs)
        self._write_extraction_issues(
            issues_sheet, board_map.values(), jobs
        )

        path = self.resolve_output_path(
            output_path, profile=profile, today=today
        )
        if path.parent:
            path.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(path)
        return path

    # ------------------------------------------------------------------
    # Data selection
    # ------------------------------------------------------------------

    def _load_boards(
        self, platforms: set[str] | None
    ) -> dict[int, Any]:
        boards = self.database.list_boards()
        if platforms is not None:
            boards = [
                board
                for board in boards
                if board.ats_platform.lower() in platforms
            ]
        return {
            board.id: board
            for board in boards
            if board.id is not None
        }

    def _is_relevant(self, job: NormalizedJob) -> bool:
        category = _coerce_category(job.match_category)
        if category is None:
            return False
        return _CATEGORY_RANK[category] >= self.minimum_rank

    def _select_relevant_jobs(
        self, jobs: Iterable[NormalizedJob]
    ) -> list[NormalizedJob]:
        relevant = [job for job in jobs if self._is_relevant(job)]
        relevant.sort(
            key=lambda job: (
                -_CATEGORY_RANK[_coerce_category(job.match_category)],
                -(job.match_score or 0.0),
                job.id or 0,
            )
        )

        selected: list[NormalizedJob] = []
        seen: set[tuple[Any, ...]] = set()
        for job in relevant:
            key = self._job_key(job)
            if key in seen:
                continue
            seen.add(key)
            selected.append(job)
        return selected

    @staticmethod
    def _job_key(job: NormalizedJob) -> tuple[Any, ...]:
        external_id = (job.external_job_id or "").strip()
        if external_id:
            return (job.company_board_id, external_id)
        return (
            job.company_board_id,
            (job.job_posting_url or "").strip().lower(),
            (job.job_title or "").strip().lower(),
        )

    @staticmethod
    def _company_name(board: Any) -> str:
        return (board.company_name or board.board_identifier or "").strip()

    # ------------------------------------------------------------------
    # Worksheet writers
    # ------------------------------------------------------------------

    def _write_relevant_jobs(
        self,
        worksheet: Worksheet,
        jobs: Sequence[NormalizedJob],
        board_map: Mapping[int, Any],
    ) -> None:
        rows: list[list[Any]] = []
        for job in jobs:
            board = board_map.get(job.company_board_id)
            if board is None:  # pragma: no cover - filtered by load_boards
                continue
            application_url = (
                job.application_url or job.final_application_url or ""
            )
            rows.append(
                [
                    self._company_name(board),
                    board.company_website or "",
                    board.ats_platform,
                    job.job_title,
                    ", ".join(job.locations),
                    job.work_mode or "",
                    job.employment_type or "",
                    job.summary or "",
                    job.description or "",
                    ", ".join(job.skills),
                    job.job_posting_url or "",
                    application_url,
                    _status_text(job.application_status),
                    job.job_status or "",
                    _excel_datetime(job.date_posted),
                    _excel_datetime(job.first_discovered_at),
                    _excel_datetime(job.last_verified_at),
                    job.match_score,
                    _status_text(job.match_category),
                    job.match_reason or "",
                ]
            )

        self._write_sheet(
            worksheet,
            RELEVANT_JOBS_HEADERS,
            rows,
            hyperlink_columns=(11, 12),
            date_columns=(15, 16, 17),
            wrap_columns=(8, 9, 20),
        )

    def _write_companies(
        self,
        worksheet: Worksheet,
        boards: Iterable[Any],
        relevant_count: Mapping[int, int],
    ) -> None:
        rows = [
            [
                self._company_name(board),
                board.company_website or "",
                board.ats_platform,
                board.board_identifier,
                board.board_url or "",
                board.discovery_source or "",
                _excel_datetime(board.first_discovered_at),
                _excel_datetime(board.last_validated_at),
                _excel_datetime(board.last_polled_at),
                _status_text(board.board_status),
                int(relevant_count.get(board.id, 0)),
            ]
            for board in sorted(boards, key=lambda item: item.id or 0)
        ]
        self._write_sheet(
            worksheet,
            COMPANIES_DISCOVERED_HEADERS,
            rows,
            hyperlink_columns=(2, 5),
            date_columns=(7, 8, 9),
            wrap_columns=(),
        )

    def _write_search_log(
        self, worksheet: Worksheet, runs: Iterable[SearchRun]
    ) -> None:
        rows = [
            [
                run.id,
                run.search_type,
                _profile_text(run.search_profile),
                run.discovery_source or "",
                run.ats_platform or "",
                run.candidate_boards_found,
                run.boards_validated,
                run.boards_polled,
                run.jobs_retrieved,
                run.new_jobs_found,
                run.relevant_jobs_found,
                _format_duration(run),
                run.status or "",
            ]
            for run in runs
        ]
        self._write_sheet(
            worksheet,
            SEARCH_LOG_HEADERS,
            rows,
            hyperlink_columns=(),
            date_columns=(),
            wrap_columns=(3,),
        )

    def _write_extraction_issues(
        self,
        worksheet: Worksheet,
        boards: Iterable[Any],
        jobs: Iterable[NormalizedJob],
    ) -> None:
        board_list = list(boards)
        job_list = list(jobs)
        rows: list[list[Any]] = []
        seen: set[tuple[Any, ...]] = set()

        def add(row: list[Any]) -> None:
            key = tuple(_status_text(value) for value in row)
            if key in seen:
                return
            seen.add(key)
            rows.append(row)

        for board in sorted(board_list, key=lambda item: item.id or 0):
            status = _coerce_board_status(board.board_status)
            if status not in _FAILED_BOARD_STATUSES:
                continue
            stage = "validation"
            if board.last_polled_at is not None and (
                board.last_validated_at is None
                or board.last_polled_at >= board.last_validated_at
            ):
                stage = "polling"
            metadata = board.metadata if isinstance(board.metadata, dict) else {}
            error = metadata.get("error")
            description = (
                str(error)
                if error
                else f"Board status is {status.value}; see registry provenance."
            )
            add(
                [
                    self._company_name(board),
                    board.ats_platform,
                    "",
                    board.board_url or "",
                    stage,
                    status.value,
                    description,
                    status.value,
                ]
            )

        board_by_id = {
            board.id: board
            for board in board_list
            if board.id is not None
        }
        sorted_jobs = sorted(job_list, key=lambda job: job.id or 0)
        for job in sorted_jobs:
            board = board_by_id.get(job.company_board_id)
            company = self._company_name(board) if board is not None else ""
            platform = board.ats_platform if board is not None else ""

            if not (job.description or "").strip():
                add(
                    [
                        company,
                        platform,
                        job.job_title,
                        job.job_posting_url or "",
                        "extraction",
                        "missing_description",
                        "No full job description was extracted.",
                        job.verification_status or "unverified",
                    ]
                )

            application_status = _coerce_application_status(
                job.application_status
            )
            verification_status = (
                (job.verification_status or "unverified").strip().lower()
            )
            has_application_url = bool((job.application_url or "").strip())
            # Report genuine verification failures or relevant jobs missing an
            # application URL; never flood the sheet with unchecked non-relevant jobs.
            is_genuine_link_issue = (
                verification_status != "unverified"
                and application_status in _FAILED_APPLICATION_STATUSES
            ) or (self._is_relevant(job) and not has_application_url)
            if is_genuine_link_issue and application_status is not None:
                add(
                    [
                        company,
                        platform,
                        job.job_title,
                        job.job_posting_url or "",
                        "application_link",
                        application_status.value,
                        f"Application link status is {application_status.value}.",
                        job.verification_status or "unverified",
                    ]
                )

        self._write_sheet(
            worksheet,
            EXTRACTION_ISSUES_HEADERS,
            rows,
            hyperlink_columns=(4,),
            date_columns=(),
            wrap_columns=(7,),
        )

    # ------------------------------------------------------------------
    # Sheet formatting
    # ------------------------------------------------------------------

    def _write_sheet(
        self,
        worksheet: Worksheet,
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        *,
        hyperlink_columns: Sequence[int],
        date_columns: Sequence[int],
        wrap_columns: Sequence[int],
    ) -> None:
        worksheet.append(list(headers))
        for row in rows:
            worksheet.append([_clean_text(value) for value in row])

        last_column = len(headers)
        last_row = max(1, worksheet.max_row)

        for cell in worksheet[1]:
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT
            cell.alignment = _HEADER_ALIGNMENT

        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = (
            f"A1:{get_column_letter(last_column)}{last_row}"
        )

        widths = _WIDTHS.get(worksheet.title, ())
        for index in range(1, last_column + 1):
            width = widths[index - 1] if index <= len(widths) else 18
            worksheet.column_dimensions[get_column_letter(index)].width = width

        hyperlink_set = set(hyperlink_columns)
        date_set = set(date_columns)
        wrap_set = set(wrap_columns)

        for row_cells in worksheet.iter_rows(
            min_row=2, max_row=last_row, max_col=last_column
        ):
            for column_index, cell in enumerate(row_cells, start=1):
                if column_index in wrap_set:
                    cell.alignment = _WRAP_TOP_ALIGNMENT
                else:
                    cell.alignment = _TOP_ALIGNMENT

                if column_index in date_set:
                    if isinstance(cell.value, datetime):
                        cell.number_format = _DATE_FORMAT
                    continue

                if column_index in hyperlink_set:
                    value = cell.value
                    if isinstance(value, str) and value.startswith(
                        ("http://", "https://")
                    ):
                        cell.hyperlink = value
                        cell.font = _LINK_FONT


def _coerce_board_status(value: BoardStatus | str | None) -> BoardStatus | None:
    if value is None:
        return None
    if isinstance(value, BoardStatus):
        return value
    try:
        return BoardStatus(str(value))
    except ValueError:
        return None


def export_workbook(
    database: Database,
    *,
    profile: SearchProfile | None = None,
    output_path: str | Path | None = None,
    minimum_category: MatchCategory | str = MatchCategory.POSSIBLE_MATCH,
    output_dir: str | Path = "output",
    filename_pattern: str = DEFAULT_FILENAME_PATTERN,
    platforms: Iterable[str] | None = None,
) -> Path:
    """Convenience wrapper around :class:`ExcelExporter`."""

    exporter = ExcelExporter(
        database,
        minimum_category=minimum_category,
        output_dir=output_dir,
        filename_pattern=filename_pattern,
    )
    return exporter.export(
        profile=profile, output_path=output_path, platforms=platforms
    )


__all__ = [
    "COMPANIES_DISCOVERED_HEADERS",
    "COMPANIES_DISCOVERED_SHEET",
    "DEFAULT_FILENAME_PATTERN",
    "EXTRACTION_ISSUES_HEADERS",
    "EXTRACTION_ISSUES_SHEET",
    "ExcelExporter",
    "RELEVANT_JOBS_HEADERS",
    "RELEVANT_JOBS_SHEET",
    "SEARCH_LOG_HEADERS",
    "SEARCH_LOG_SHEET",
    "default_filename",
    "export_workbook",
]
