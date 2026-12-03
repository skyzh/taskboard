"""Load operator website branding and render it in the board document."""

from dataclasses import dataclass
from hashlib import sha256
from html import escape
from io import BytesIO
from pathlib import Path
import re

from PIL import Image


DEFAULT_NAME = "Taskboard"
CREDIT_MODES = {"hidden", "footer", "below-name", "both"}
ICON_FORMATS = {".png": ("PNG", "image/png"), ".ico": ("ICO", "image/x-icon")}
MAX_ICON_BYTES = 1024 * 1024
DEFAULT_ICON_LINK = re.compile(rb'<link rel="icon"[^>]*>')


@dataclass(frozen=True)
class SiteIcon:
    content: bytes
    mime_type: str
    digest: str

    def href(self, prefix):
        return f"{prefix}/site-icon?v={self.digest}"


@dataclass(frozen=True)
class SiteBranding:
    name: str = DEFAULT_NAME
    credit: str | None = None
    icon: SiteIcon | None = None

    def document(self, html, prefix):
        name = escape(self.name)
        metadata = (f'<title>{name}</title>'
                    f'<meta name="tasks-site-name" content="{name}">'
                    f'<meta name="tasks-site-credit" content="{self.credit}">')
        html = html.replace(b"<title>Taskboard</title>", metadata.encode(), 1)
        if self.icon is not None:
            href = escape(self.icon.href(prefix), quote=True)
            link = f'<link rel="icon" type="{self.icon.mime_type}" href="{href}">'.encode()
            html = DEFAULT_ICON_LINK.sub(lambda _: link, html, count=1)
        return html


def icon_from_bytes(path, content):
    try:
        if not path.is_absolute() or len(content) > MAX_ICON_BYTES:
            raise ValueError
        image_format, media_type = ICON_FORMATS[path.suffix.lower()]
        with Image.open(BytesIO(content), formats=[image_format]) as image:
            if max(image.size) > 1024:
                raise ValueError
            image.verify()
    except (OSError, KeyError, RuntimeError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError(
            "Set TASKS_SITE_ICON_FILE to an absolute path to a valid PNG or ICO, up to 1 MiB and 1024 px per side."
        ) from None
    return SiteIcon(content, media_type, sha256(content).hexdigest())


def read_icon(value):
    try:
        path = Path(value).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise ValueError
        with path.open("rb") as source:
            content = source.read(MAX_ICON_BYTES + 1)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(
            "Set TASKS_SITE_ICON_FILE to an absolute path to a valid PNG or ICO, up to 1 MiB and 1024 px per side."
        ) from None
    return icon_from_bytes(path, content)


def configuration(environment, *, load_icon=read_icon):
    raw_name = environment.get("TASKS_SITE_NAME")
    icon_file = environment.get("TASKS_SITE_ICON_FILE")
    credit = environment.get("TASKS_SITE_CREDIT") or "footer"
    if credit not in CREDIT_MODES:
        raise ValueError("Set TASKS_SITE_CREDIT to hidden, footer, below-name, or both.")
    if raw_name:
        name = raw_name.strip()
        if not 0 < len(name) <= 160 or not raw_name.isprintable():
            raise ValueError("Set TASKS_SITE_NAME to a one-line website title of at most 160 characters.")
    else:
        name = DEFAULT_NAME
    if not (raw_name or icon_file):
        return SiteBranding()
    return SiteBranding(name, credit, load_icon(icon_file) if icon_file else None)
