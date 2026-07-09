"""Tightened extraction routing: image coverage, embedded images, HTML, EXIF."""

from __future__ import annotations

import zipfile
from io import BytesIO

from lit_agent_studio.agents.normalizer.extractors.email_extract import _strip_html
from lit_agent_studio.agents.normalizer.extractors.office import _embedded_images
from lit_agent_studio.agents.normalizer.extractors.pdf import _image_coverage


class _StubPage:
    def __init__(self, width, height, images):
        self.width = width
        self.height = height
        self.images = images


def _png(width, height) -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()


# ── image coverage (the routing signal) ───────────────────────────────────────
def test_image_coverage_logo_is_low():
    # a 60x40 logo on a 600x800 page → 0.5% coverage
    page = _StubPage(600, 800, [{"x0": 0, "x1": 60, "top": 0, "bottom": 40}])
    assert _image_coverage(page) < 0.05


def test_image_coverage_full_page_scan_is_high():
    page = _StubPage(600, 800, [{"x0": 0, "x1": 600, "top": 0, "bottom": 800}])
    assert _image_coverage(page) > 0.95


def test_image_coverage_pasted_figure_crosses_threshold():
    # a 300x400 figure on a 600x800 page → 25% → above the 0.15 default
    page = _StubPage(600, 800, [{"x0": 0, "x1": 300, "top": 0, "bottom": 400}])
    assert _image_coverage(page) > 0.15


def test_image_coverage_handles_no_images():
    assert _image_coverage(_StubPage(600, 800, [])) == 0.0


# ── office embedded images ─────────────────────────────────────────────────────
def test_embedded_images_keeps_big_skips_tiny():
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", "<doc/>")
        zf.writestr("word/media/scan.png", _png(300, 300))  # content image
        zf.writestr("word/media/icon.png", _png(50, 50))  # decorative
        zf.writestr("word/media/notes.txt", b"not an image")
    warnings: list[str] = []
    imgs = _embedded_images(buf.getvalue(), "word/media/", warnings)
    names = {a.filename for a in imgs}
    assert names == {"scan.png"}  # tiny + non-image skipped


# ── email HTML → text ──────────────────────────────────────────────────────────
def test_strip_html_extracts_text_drops_script():
    html = "<html><body><p>Hello world</p><script>evil()</script><p>Second</p></body></html>"
    text = _strip_html(html)
    assert "Hello world" in text and "Second" in text
    assert "evil" not in text
