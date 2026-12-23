"""SW-LC01 Markdown heading contract; see learning-content-port.md.

Public port: heading_violations. The host reads templates and maps errors.
"""

import re
from collections.abc import Iterable


_HEADING = re.compile(r"(?m)^(#{1,6})\s+(.*\S)\s*$")


def heading_violations(
    template: str, rendered: str, required: Iterable[str],
) -> tuple[list[str], list[str]]:
    """Return unknown headings in document order and sorted missing headings.

    This preserves Study Workspace's shallow structural check. It does not
    claim that the explanation is correct or its sources have been read.
    """
    template_headings = {match.group(2) for match in _HEADING.finditer(template)}
    rendered_headings = [match.group(2) for match in _HEADING.finditer(rendered)]
    unknown = [heading for heading in rendered_headings if heading not in template_headings]
    missing = sorted(set(required) - set(rendered_headings))
    return unknown, missing
