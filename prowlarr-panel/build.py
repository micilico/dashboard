#!/usr/bin/env python3
"""Build script: concatenate CSS and JS into dist/."""
import hashlib
import re
import shutil
import sys
from pathlib import Path

# Editable installs of dashboard-common may not expose `common` on sys.path
# (setuptools editable finder mapping), so make the import explicit.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common import resolve_css_imports
from common.shell import render_shell_files

ROOT = Path(__file__).parent

STATIC = ROOT / "prowlarr_panel" / "static"
COMMON = ROOT / "common" if (ROOT / "common").exists() else ROOT.parent / "common"
DIST = STATIC / "dist"

DIST.mkdir(parents=True, exist_ok=True)

render_shell_files(STATIC, {"index.html": "prowlarr"})

# Self-hosted fonts must live next to the generated bundle so relative URLs
# keep working behind any configured public prefix.
font_source = COMMON / "fonts" / "Inter-Variable.woff2"
font_destination = STATIC / "fonts" / font_source.name
font_destination.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(font_source, font_destination)

# CSS
css_content = resolve_css_imports(COMMON / "css" / "index.css")

for f in [STATIC / "app.css"]:
    if f.exists():
        css_content += "\n" + resolve_css_imports(f)

# CSS modules
css_module_dir = STATIC / "css"
if css_module_dir.exists():
    for module in sorted(css_module_dir.glob("*.css")):
        css_content += "\n" + resolve_css_imports(module)

(DIST / "app.min.css").write_text(css_content, encoding="utf-8")

# JS
js_files = [
    COMMON / "js" / "api.js",
    COMMON / "js" / "dom.js",
    COMMON / "js" / "live.js",
    COMMON / "js" / "navigation.js",
    COMMON / "js" / "focus-trap.js",
    STATIC / "app.js",
]
js_content = "\n".join(
    f.read_text(encoding="utf-8") for f in js_files if f.exists()
)
(DIST / "app.min.js").write_text(js_content, encoding="utf-8")


def content_version(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


versions = {
    "app.min.css": content_version(DIST / "app.min.css"),
    "app.min.js": content_version(DIST / "app.min.js"),
}
index_path = STATIC / "index.html"
index_html = index_path.read_text(encoding="utf-8")
for filename, version in versions.items():
    index_html = re.sub(
        rf'(\./static/dist/{re.escape(filename)})(?:\?v=[^"\']+)?',
        rf'\1?v={version}',
        index_html,
    )
index_html = re.sub(r'(\./config\.js)(?:\?v=[^"\']+)?', r'\1?v=' + versions["app.min.js"], index_html)
index_path.write_text(index_html, encoding="utf-8")

print(f"Build complete: {DIST}/app.min.css?v={versions['app.min.css']} + app.min.js?v={versions['app.min.js']}")
