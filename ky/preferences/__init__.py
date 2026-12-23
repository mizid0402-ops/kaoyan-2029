"""M63 (``contracts/preferences.md``): preferences parsing, loading and configuration check.

Public interfaces: ``Preferences``, ``parse_preferences``, ``load_preferences``,
``ConfigFinding``, ``check_config``.
"""

from .check import ConfigFinding, check_config
from .port import Preferences, load_preferences, parse_preferences

__all__ = ["ConfigFinding", "Preferences", "check_config", "load_preferences", "parse_preferences"]
