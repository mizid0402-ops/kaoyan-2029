"""goal_ui standalone static frontend assets (contracts/goal_ui.md).

Public ports: list_assets, read_asset, asset_content_type, render_inline_html.
"""

from .assets import asset_content_type, list_assets, read_asset, render_inline_html

__all__ = ["asset_content_type", "list_assets", "read_asset", "render_inline_html"]
