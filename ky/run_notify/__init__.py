"""M52 run notice; see contracts/run_notify.md.

Public port: ``send_notice`` delivers one :class:`Notice` through the registered
``settings.notify_script`` at most once per day and notice key. The caller (M47's CLI today)
decides what is worth a notice and supplies the function that runs the script.
"""

from .port import Notice, send_notice

__all__ = ["Notice", "send_notice"]
