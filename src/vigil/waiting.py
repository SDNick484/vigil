"""Moved to `vigil.harness.claude.waiting` and `vigil.waiting_labels`. This path is kept for one
release (#109)."""

from vigil.harness.claude.waiting import QUESTION_TOOL as QUESTION_TOOL
from vigil.harness.claude.waiting import TAIL_BYTES as TAIL_BYTES
from vigil.harness.claude.waiting import classify_tail as classify_tail
from vigil.harness.claude.waiting import clear_cache as clear_cache
from vigil.harness.claude.waiting import transcript_end as transcript_end
from vigil.harness.claude.waiting import waiting_on as waiting_on
from vigil.harness.claude.waiting import with_registry as with_registry
from vigil.waiting_labels import LABELS as LABELS
from vigil.waiting_labels import NEEDS_YOU as NEEDS_YOU
from vigil.waiting_labels import needs_you as needs_you
