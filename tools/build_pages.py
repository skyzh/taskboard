"""Package the public Taskboard homepage and redirect former demo links."""

import argparse
from pathlib import Path

from check_summary_demo import check, read_public_file

HOMEPAGE_FILES = ("homepage.css", "sitemap.xml")
SQUAD_AVATARS = ("beacon", "loom", "caliper", "prism", "gauge", "herald", "archivist", "meter")


def page_with_tracking(source, tracking):
    page = read_public_file(source, source.name)
    if page.count(b"</head>") != 1:
        raise ValueError(f"Expected one closing head tag in {source}")
    return page.replace(b"</head>", tracking + b"</head>", 1)


def build(demo, homepage, output):
    assets = check(demo)
    home_files = {name: read_public_file(homepage / name, name) for name in HOMEPAGE_FILES}
    portrait_source = Path(__file__).resolve().parents[1] / "docs/sponsor/avatars"
    portraits = {name: read_public_file(portrait_source / f"{name}.svg", f"portrait for {name}") for name in SQUAD_AVATARS}
    tracking = read_public_file(homepage / "analytics.html", "analytics.html")
    home_index = page_with_tracking(homepage / "index.html", tracking)
    output.mkdir(parents=True)
    (output / "demo").mkdir()
    for relative in assets:
        target = output / "board" / relative
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(read_public_file(demo / relative, relative))
    # Preserve old bookmarks to the landing page.
    (output / "demo" / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="robots" content="noindex"><meta http-equiv="refresh" content="0;url=../">'
        '<title>Taskboard</title><a href="../">Open Taskboard</a></html>',
        encoding="utf-8",
    )
    (output / "assets").mkdir()
    for name, data in portraits.items():
        (output / "assets" / f"{name}.svg").write_bytes(data)
    (output / "index.html").write_bytes(home_index)
    for name, data in home_files.items():
        (output / name).write_bytes(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("demo", type=Path)
    parser.add_argument("homepage", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.demo, args.homepage, args.output)
