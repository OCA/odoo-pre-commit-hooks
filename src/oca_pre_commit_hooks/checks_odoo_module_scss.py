import os
import re
from typing import Sequence, Set, Union

from oca_pre_commit_hooks import utils
from oca_pre_commit_hooks.base_checker import BaseChecker

# `#{...}` is the Sass interpolation and has braces of its own
FONT_FACE_RE = re.compile(r"@font-face\s*\{(?P<body>(?:[^{}]|#\{[^{}]*\})*)\}", re.IGNORECASE)
URL_RE = re.compile(
    r"url\(\s*(?P<quote>[\"']?)(?P<url>[^\"')]+)(?P=quote)\s*\)"
    r"(?P<format>\s*format\(\s*(?P<fquote>[\"']?)[\w-]+(?P=fquote)\s*\))?",
    re.IGNORECASE,
)
ICON_FONT_RE = re.compile(r"icon|awesome|glyph", re.IGNORECASE)
COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
# Font containers that a browser downloads without compression (or with the weaker zlib of WOFF 1)
LEGACY_FONT_EXTS = {".otf", ".ttf", ".eot", ".woff"}
# The bundles of the PDF reports (`web.report_assets_common`, `web.report_assets_pdf`,
# `snailmail.report_assets_snailmail`...). wkhtmltopdf renders them with an old QtWebKit
# that cannot read WOFF2, so their fonts have to stay as .ttf/.otf
PDF_REPORT_BUNDLE_RE = re.compile(r"(?:^|\.)report_assets\w*$")


def blank_comments(content):
    """Replace the comments with spaces keeping the length, so that the offsets
    (and the line numbers computed from them) are the ones of the original file.
    The `//` of a `url(https://...)` or of a `"//host/path"` is not a comment: a line comment
    starts at the beginning of the line or after a space, `;`, `{` or `}`."""

    def blank(match):
        text = match.group(0)
        if text.startswith("//") and match.start() > 0 and content[match.start() - 1] not in " \t\n;{}":
            return text
        return re.sub(r"[^\n]", " ", text)

    return COMMENT_RE.sub(blank, content)


def last_declaration_indent(clean, body_start, last):
    """The indentation of the line where the last declaration of a block starts (a `src` with
    several lines is indented as its first line, not as its last one)"""
    depth, quote, begin = 0, "", body_start
    for index in range(body_start, last):
        char = clean[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char == ";" and not depth and index < last - 1:
            begin = index + 1
    begin += len(clean[begin:last]) - len(clean[begin:last].lstrip())
    line_start = clean.rfind("\n", 0, begin) + 1
    return re.match(r"[ \t]*", clean[line_start:begin]).group(0)


class ChecksOdooModuleSCSS(BaseChecker):
    def __init__(
        self,
        manifest_datas: Union[Sequence, None] = None,
        module_name: str = None,
        enable: Union[Set, None] = None,
        disable: Union[Set, None] = None,
        module_version: Union[str, None] = None,
        autofix: bool = False,
    ):
        super().__init__(enable, disable, module_name, module_version=module_version, autofix=autofix)
        self.manifest_datas = manifest_datas or []

    @staticmethod
    def _is_pdf_report_asset(manifest_data):
        """The file is listed in a bundle that wkhtmltopdf renders (decided from the `assets`
        of the manifest, so it does not depend on the name or the place of the file)"""
        return any(PDF_REPORT_BUNDLE_RE.search(bundle) for bundle in manifest_data.get("bundles", ()))

    @staticmethod
    def _read(manifest_data):
        try:
            with open(manifest_data["filename"], encoding="UTF-8", newline="") as f_scss:
                return f_scss.read()
        except (FileNotFoundError, UnicodeDecodeError):
            return None

    @staticmethod
    def _url_path(url):
        """The path of a `url()` without the query string and the fragment (`font.eot?#iefix`)"""
        return re.split(r"\?|#(?!\{)", url, maxsplit=1)[0]

    @staticmethod
    def _resolve_url(url, scss_filename):
        """Return the file of the `url()` in the file system, or None if it cannot be told.

        `/module/static/..` is served from the addons path, so the module is a sibling
        directory of the module that has the scss. Any other path is relative to the scss file.
        """
        if re.match(r"^(?:[a-z]+:)?//|^data:", url, re.IGNORECASE):
            return None
        scss_dir = os.path.dirname(scss_filename)
        if not url.startswith("/"):
            return os.path.normpath(os.path.join(scss_dir, url))
        module_root = scss_dir
        while module_root and module_root != os.path.dirname(module_root):
            if os.path.isfile(os.path.join(module_root, "__manifest__.py")) or os.path.isfile(
                os.path.join(module_root, "__openerp__.py")
            ):
                return os.path.normpath(os.path.join(os.path.dirname(module_root), url.lstrip("/")))
            module_root = os.path.dirname(module_root)
        return None

    @utils.only_required_for_checks("scss-font-legacy-format")
    def check_scss_font_legacy_format(self):
        """* Check scss-font-legacy-format

        A `@font-face` serves its font as `.otf`, `.ttf`, `.eot` or `.woff` and no `.woff2`.
        WOFF2 compresses the font with Brotli: the same font weighs about 50-70 % less than
        the `.ttf`/`.otf` (an uncompressed container made for the desktop) and about 20-30 % less
        than `.woff` (zlib). Every browser still supported reads it (Chrome 36, Firefox 39,
        Safari 12, Edge 14), so no other format is needed as a fallback in a browser
        (wkhtmltopdf does not read WOFF2, so the stylesheets of the report bundles are skipped).
        With the default `font-display` the text stays invisible while the font downloads, so
        its size shows in the First and Largest Contentful Paint
        (GTmetrix: "Enormous network payloads").

        To migrate a font keep its glyphs and convert only the container:
        `pip install fonttools brotli && fonttools ttLib.woff2 compress Font.otf`
        (or `woff2_compress Font.otf`), commit the new `.woff2`, point the `url()` to it with
        `format("woff2")` and delete the old file. Convert `.eot` and `.svg` fonts from the
        original `.ttf`/`.otf`.

        Only the stylesheets that the manifest lists in `assets` are read: a Sass partial that is only
        reached through an `@import`, a `.sass` or `.less` file is not.
        The stylesheets of the PDF report bundles are not reported (the bundle is read from the
        `assets` of the manifest: `web.report_assets_common`, `web.report_assets_pdf`,
        `snailmail.report_assets_snailmail`...). wkhtmltopdf renders them with an old QtWebKit
        that cannot read WOFF2, so their fonts must stay as `.ttf` or `.otf`.

        The autofix rewrites the `url()` and its `format()` when the `.woff2` is already next
        to the old file. It does not convert the font: the conversion is a binary file that
        has to be reviewed and committed.
        """
        for manifest_data in self.manifest_datas:
            if self._is_pdf_report_asset(manifest_data):
                continue
            content = self._read(manifest_data)
            if content is None:
                continue
            clean = blank_comments(content)
            replacements = []
            for face in FONT_FACE_RE.finditer(clean):
                body_start = face.start("body")
                urls = list(URL_RE.finditer(face.group("body")))
                exts = {os.path.splitext(self._url_path(u.group("url")))[1].lower() for u in urls}
                if ".woff2" in exts or not exts & LEGACY_FONT_EXTS:
                    continue
                legacy = [
                    u for u in urls if os.path.splitext(self._url_path(u.group("url")))[1].lower() in LEGACY_FONT_EXTS
                ]
                first = legacy[0]
                line = clean.count("\n", 0, body_start + first.start()) + 1
                legacy_exts = sorted(exts & LEGACY_FONT_EXTS)
                self.register_error(
                    code="scss-font-legacy-format",
                    message=f"`@font-face` serves its font as {', '.join(legacy_exts)} and not as `.woff2`",
                    info=(
                        "WOFF2 (Brotli) weighs about 50-70 % less than .ttf/.otf and 20-30 % less than .woff, "
                        "and every supported browser reads it. Convert: "
                        "`fonttools ttLib.woff2 compress Font.otf` (pip install fonttools brotli), "
                        'then use `url("Font.woff2") format("woff2")` and delete the old file'
                    ),
                    filepath=manifest_data["filename_short"],
                    line=line,
                )
                if not self.autofix:
                    continue
                for url_match in legacy:
                    url_path = self._url_path(url_match.group("url"))
                    target = self._resolve_url(url_path, manifest_data["filename"])
                    new_url = os.path.splitext(url_path)[0] + ".woff2"
                    if not target or not os.path.isfile(os.path.splitext(target)[0] + ".woff2"):
                        continue
                    quote = url_match.group("quote")
                    new_text = f"url({quote}{new_url}{quote})"
                    if url_match.group("format"):
                        fquote = url_match.group("fquote")
                        new_text += f" format({fquote}woff2{fquote})"
                    replacements.append((body_start + url_match.start(), body_start + url_match.end(), new_text))
            if not replacements:
                continue
            for start, end, new_text in sorted(replacements, reverse=True):
                content = content[:start] + new_text + content[end:]
            utils.perform_fix(manifest_data["filename"], content.encode("UTF-8"))

    @utils.only_required_for_checks("scss-font-display-missing")
    def check_scss_font_display_missing(self):
        """* Check scss-font-display-missing

        A `@font-face` without `font-display`. The browser then uses `auto`, which in practice
        is `block`: the text that uses the font stays invisible until the font arrives, up to
        3 seconds, before it falls back (the "flash of invisible text"). That delays the First
        and Largest Contentful Paint of every page that has text in that font (GTmetrix:
        "Ensure text remains visible during webfont load").

        `font-display: swap` paints the text at once with the fallback font and swaps it when the
        font is ready. Prefer `optional` for a decorative font that may be skipped on a slow
        connection, because it never moves the text (no layout shift). An icon font needs `block`:
        while it downloads the browser must wait for it, because a fallback font paints the code
        points of the icons as unrelated characters.

        The stylesheets of the PDF report bundles are not reported: wkhtmltopdf does not paint the
        text progressively, so `font-display` has no effect there.

        The autofix adds `font-display: swap;` as the last declaration of the `@font-face`.
        """
        for manifest_data in self.manifest_datas:
            if self._is_pdf_report_asset(manifest_data):
                continue
            content = self._read(manifest_data)
            if content is None:
                continue
            clean = blank_comments(content)
            eol = "\r\n" if "\r\n" in content else "\n"
            insertions = []
            for face in FONT_FACE_RE.finditer(clean):
                body = face.group("body")
                if re.search(r"(?<![\w-])font-display\s*:", body, re.IGNORECASE):
                    continue
                self.register_error(
                    code="scss-font-display-missing",
                    message="`@font-face` without `font-display`",
                    info=(
                        "Without it the text stays invisible while the font downloads. "
                        "Add `font-display: swap;` (`optional` for a decorative font, `block` for an icon font)"
                    ),
                    filepath=manifest_data["filename_short"],
                    line=clean.count("\n", 0, face.start()) + 1,
                )
                if not self.autofix or ICON_FONT_RE.search(body.split("src", 1)[0]):
                    continue
                body_end = face.end("body")
                last = len(clean[:body_end].rstrip())
                separator = "" if clean[last - 1] == ";" else ";"
                last_line_start = clean.rfind("\n", 0, last) + 1
                if "\n" in body and last_line_start > face.start("body"):
                    indent = last_declaration_indent(clean, face.start("body"), last)
                    text = f"{separator}{eol}{indent}font-display: swap;"
                    line_end = clean.find("\n", last, body_end)
                    if line_end != -1 and not clean[last:line_end].strip():
                        last = line_end - 1 if clean[line_end - 1] == "\r" else line_end
                else:
                    text = f"{separator} font-display: swap;"
                insertions.append((last, text))
            if not insertions:
                continue
            for position, text in sorted(insertions, reverse=True):
                content = content[:position] + text + content[position:]
            utils.perform_fix(manifest_data["filename"], content.encode("UTF-8"))
