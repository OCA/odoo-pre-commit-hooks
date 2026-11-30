import pytest

from oca_pre_commit_hooks.checks_odoo_module_scss import ChecksOdooModuleSCSS

CODE = "scss-font-legacy-format"


def run_check(path, autofix=False, bundles=()):
    manifest_data = {
        "filename": str(path),
        "filename_short": path.name,
        "data_section": "assets",
        "bundles": list(bundles),
    }
    checker = ChecksOdooModuleSCSS([manifest_data], "module", {CODE}, set(), autofix=autofix)
    checker.check_scss_font_legacy_format()
    return checker.checks_errors


@pytest.fixture(name="addon")
def make_addon(tmp_path):
    """tmp/addons/module with a manifest and a font folder, the scss of the tests goes in static/src/scss"""
    root = tmp_path / "addons" / "module"
    (root / "static" / "src" / "scss").mkdir(parents=True)
    (root / "static" / "src" / "font").mkdir(parents=True)
    (root / "__manifest__.py").write_text("{'name': 'x'}")
    return root


def write(addon, content, name="fonts.scss"):
    path = addon / "static" / "src" / "scss" / name
    path.write_bytes(content.encode("UTF-8"))
    return path


def add_font(addon, name):
    (addon / "static" / "src" / "font" / name).write_bytes(b"x")


def test_sass_interpolation_in_the_face_is_read(addon):
    path = write(addon, '@font-face {\n    font-family: "A";\n    src: url(#{$font-path}/a.ttf?v=1#{$suffix});\n}\n')
    errors = run_check(path)
    assert [error.code for error in errors] == [CODE]
    assert errors[0].position.line == 3


def test_url_of_another_site_is_not_a_comment(addon):
    path = write(addon, '@font-face {\n    src: url(https://cdn.example.com/a.ttf) format("truetype");\n}\n')
    assert [error.position.line for error in run_check(path)] == [2]


def test_unreadable_file_is_skipped(addon):
    path = addon / "static" / "src" / "scss" / "latin1.scss"
    path.write_bytes(b'@font-face { src: url("a.ttf"); } /* \xe9 */')
    assert not run_check(path)


def test_missing_file_is_skipped(addon):
    assert not run_check(addon / "static" / "src" / "scss" / "missing.scss")


def test_relative_url_is_fixed_when_the_woff2_exists(addon):
    add_font(addon, "a.woff2")
    path = write(addon, '@font-face {\n    src: url("../font/a.ttf") format("truetype");\n}\n')
    run_check(path, autofix=True)
    assert 'url("../font/a.woff2") format("woff2")' in path.read_text()


def test_quotes_of_the_url_and_the_format_are_kept(addon):
    add_font(addon, "a.woff2")
    add_font(addon, "b.woff2")
    path = write(
        addon,
        "@font-face {\n    src: url('../font/a.otf') format('opentype');\n}\n"
        "@font-face {\n    src: url(../font/b.eot) format(embedded-opentype);\n}\n",
    )
    run_check(path, autofix=True)
    content = path.read_text()
    assert "url('../font/a.woff2') format('woff2')" in content
    assert "url(../font/b.woff2) format(woff2)" in content


def test_line_endings_are_kept_by_the_autofix(addon):
    add_font(addon, "a.woff2")
    path = write(addon, '@font-face {\r\n    src: url("../font/a.ttf");\r\n}\r\n')
    run_check(path, autofix=True)
    content = path.read_bytes()
    assert b"a.woff2" in content
    assert content.count(b"\r\n") == 3
    assert content.count(b"\n") == 3


def test_second_pass_changes_nothing(addon):
    add_font(addon, "a.woff2")
    path = write(addon, '@font-face {\n    src: url("../font/a.ttf") format("truetype");\n}\n')
    run_check(path, autofix=True)
    once = path.read_bytes()
    assert not run_check(path, autofix=True)
    assert path.read_bytes() == once


def test_font_of_another_module_without_the_woff2_is_not_touched(addon):
    path = write(addon, '@font-face {\n    src: url("/other/static/a.ttf");\n}\n')
    errors = run_check(path, autofix=True)
    assert len(errors) == 1
    assert "/other/static/a.ttf" in path.read_text()


def test_url_that_cannot_be_resolved_is_reported_and_not_fixed(tmp_path):
    scss = tmp_path / "loose.scss"
    scss.write_text('@font-face {\n    src: url("/module/static/a.ttf");\n}\n')
    assert len(run_check(scss, autofix=True)) == 1
    assert "a.ttf" in scss.read_text()


@pytest.mark.parametrize(
    "bundle", ["web.report_assets_pdf", "web.report_assets_common", "snailmail.report_assets_snailmail"]
)
def test_report_bundles_are_skipped(addon, bundle):
    add_font(addon, "a.woff2")
    path = write(addon, '@font-face {\n    src: url("../font/a.ttf");\n}\n')
    assert not run_check(path, autofix=True, bundles=[bundle])
    assert "a.ttf" in path.read_text()


def test_a_file_in_a_report_bundle_and_a_frontend_one_is_skipped(addon):
    path = write(addon, '@font-face {\n    src: url("../font/a.ttf");\n}\n')
    assert not run_check(path, bundles=["web.assets_frontend", "web.report_assets_pdf"])


def test_frontend_bundle_is_reported(addon):
    path = write(addon, '@font-face {\n    src: url("../font/a.ttf");\n}\n')
    assert len(run_check(path, bundles=["web.assets_frontend"])) == 1
