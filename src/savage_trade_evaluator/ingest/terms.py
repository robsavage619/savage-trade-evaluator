"""Sources whose terms bar the scripted fetchers in this project.

Decision D8 (2026-12-16, ``docs/RESEARCH_LAB_PLAN.md`` section 4 in padres-analytics):
the terms restrict FanGraphs access to its own interface and ban automated scripts on
MLB.com. Stored data stays, private and unpublished, and the parsers stay.
"""

from __future__ import annotations


class FetchNotAllowedError(PermissionError):
    """A scripted fetch that decision D8 forbids.

    Not a ``RuntimeError``, so ingests that collect failures and carry on cannot
    absorb it.
    """


def refuse_scripted_fetch(source: str) -> None:
    """Refuse to fetch from ``source``. Always raises.

    Args:
        source: Site named in the error.

    Raises:
        FetchNotAllowedError: Always.
    """
    raise FetchNotAllowedError(
        f"Scripted {source} fetches are off (decision D8, 2026-12-16): the site's terms "
        "bar them. Stored data and caches are unaffected. See "
        "padres-analytics/docs/RESEARCH_LAB_PLAN.md section 4."
    )
