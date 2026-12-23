"""SW-LC01 portable learning-content ports; see learning-content-port.md.

Exports collect_sources and heading_violations. Hosts supply selection policy,
file reads, storage and exception types; this package has no workspace imports.
"""

from .context import collect_sources
from .markdown import heading_violations
from .catalog import read_module_catalog

__all__ = ["collect_sources", "heading_violations", "read_module_catalog"]
