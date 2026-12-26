"""What a session's transcripts record, without their content (spec
`docs/superpowers/specs/2026-11-28-vigil-analysis-design.md`)."""

from vigil.analysis.cache import NotAnalysed, fingerprint, load_report
from vigil.analysis.project import project_report
from vigil.analysis.records import FORMAT
from vigil.analysis.report import DETAIL_KEYS, check_report, summary_of
from vigil.analysis.session import analyze_session

__all__ = [
    "DETAIL_KEYS",
    "FORMAT",
    "analyze_session",
    "check_report",
    "fingerprint",
    "NotAnalysed",
    "load_report",
    "project_report",
    "summary_of",
]
