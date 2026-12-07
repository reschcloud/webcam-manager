# ruff: noqa: E501 (MDI path data)
"""Icons from Material Design Icons (MDI) 7.4.47 by Pictogrammers.

The paths come from the npm package @mdi/js (Apache License 2.0). Use only MDI icons
in the GUI. Add a new icon here with its MDI name.
"""

from __future__ import annotations

from markupsafe import Markup

MDI_PATHS: dict[str, str] = {
    "dots-horizontal": (
        "M16,12A2,2 0 0,1 18,10A2,2 0 0,1 20,12A2,2 0 0,1 18,14A2,2 0 0,1 16,12M10,12A2,2 0 0,1 12,10A2,2 0 0,1 14,12A2,2 0 0,1 12,14A2,2 0 0,1 10,12M4,12A2,2 0 0,1 6,10A2,2 0 0,1 8,12A2,2 0 0,1 6,14A2,2 0 0,1 4,12Z"
    ),
    "webcam": (
        "M12,2A7,7 0 0,1 19,9A7,7 0 0,1 12,16A7,7 0 0,1 5,9A7,7 0 0,1 12,2M12,4A5,5 0 0,0 7,9A5,5 0 0,0 12,14A5,5 0 0,0 17,9A5,5 0 0,0 12,4M12,6A3,3 0 0,1 15,9A3,3 0 0,1 12,12A3,3 0 0,1 9,9A3,3 0 0,1 12,6M6,22A2,2 0 0,1 4,20C4,19.62 4.1,19.27 4.29,18.97L6.11,15.81C7.69,17.17 9.75,18 12,18C14.25,18 16.31,17.17 17.89,15.81L19.71,18.97C19.9,19.27 20,19.62 20,20A2,2 0 0,1 18,22H6Z"
    ),
    "folder-network-outline": (
        "M15 20C15 19.45 14.55 19 14 19H13V17H19C20.11 17 21 16.11 21 15V7C21 5.9 20.11 5 19 5H13L11 3H5C3.9 3 3 3.9 3 5V15C3 16.11 3.9 17 5 17H11V19H10C9.45 19 9 19.45 9 20H2V22H9C9 22.55 9.45 23 10 23H14C14.55 23 15 22.55 15 22H22V20H15M5 15V7H19V15H5Z"
    ),
    "folder-key-network-outline": (
        "M9 8C7.3 8 6 9.3 6 11S7.3 14 9 14C10.3 14 11.4 13.2 11.8 12H14V14H16V12H18V10H11.8C11.4 8.8 10.3 8 9 8M9 12C8.4 12 8 11.6 8 11S8.4 10 9 10 10 10.4 10 11 9.6 12 9 12M15 20C15 19.5 14.6 19 14 19H13V17H19C20.1 17 21 16.1 21 15V7C21 5.9 20.1 5 19 5H13L11 3H5C3.9 3 3 3.9 3 5V15C3 16.1 3.9 17 5 17H11V19H10C9.4 19 9 19.5 9 20H2V22H9C9 22.5 9.4 23 10 23H14C14.6 23 15 22.5 15 22H22V20H15M5 15V7H19V15H5Z"
    ),
    "console-network-outline": (
        "M15,20A1,1 0 0,0 14,19H13V17H17A2,2 0 0,0 19,15V5A2,2 0 0,0 17,3H7A2,2 0 0,0 5,5V15A2,2 0 0,0 7,17H11V19H10A1,1 0 0,0 9,20H2V22H9A1,1 0 0,0 10,23H14A1,1 0 0,0 15,22H22V20H15M7,15V5H17V15H7M8,6.89L11.56,10.45L8,14H10.53L13.45,11.08C13.78,10.74 13.78,10.18 13.45,9.82L10.5,6.89H8M16,12.22H13.33V14H16V12.22Z"
    ),
    "email-outline": (
        "M22 6C22 4.9 21.1 4 20 4H4C2.9 4 2 4.9 2 6V18C2 19.1 2.9 20 4 20H20C21.1 20 22 19.1 22 18V6M20 6L12 11L4 6H20M20 18H4V8L12 13L20 8V18Z"
    ),
    "send-outline": (
        "M4 6.03L11.5 9.25L4 8.25L4 6.03M11.5 14.75L4 17.97V15.75L11.5 14.75M2 3L2 10L17 12L2 14L2 21L23 12L2 3Z"
    ),
}

# The MDI icon for each destination type. MDI has no Telegram logo. Each type has
# its own colour in style.css (.dest-<type>).
DESTINATION_ICONS = {
    "ftps": "folder-network-outline",
    "sftp": "folder-key-network-outline",
    "scp": "console-network-outline",
    "email": "email-outline",
    "telegram": "send-outline",
}


def mdi(name: str, size: int = 18, label: str | None = None, cls: str = "mdi") -> Markup:
    """An inline SVG of an MDI icon. Without a label, screen readers ignore it."""
    path = MDI_PATHS[name]
    aria = f' role="img" aria-label="{Markup.escape(label)}"' if label else ' aria-hidden="true"'
    return Markup(
        f'<svg class="{cls}" width="{int(size)}" height="{int(size)}" viewBox="0 0 24 24" '
        f'fill="currentColor"{aria}><path d="{path}"/></svg>'
    )


def destination_icon(protocol: str, size: int = 18, label: bool = False) -> Markup:
    """The MDI icon of a destination type. With ``label``, the type is its text label."""
    labels = {
        "ftps": "FTPS",
        "sftp": "SFTP",
        "scp": "SCP",
        "email": "Email",
        "telegram": "Telegram",
    }
    name = DESTINATION_ICONS.get(protocol, "folder-network-outline")
    text = labels.get(protocol, protocol.upper()) if label else None
    kind = protocol if protocol in labels else "ftps"
    return mdi(name, size, text, f"mdi dest-icon dest-{kind}")
