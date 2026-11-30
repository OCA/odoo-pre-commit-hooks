import pytest

from oca_pre_commit_hooks.checks_odoo_module_scss import ChecksOdooModuleSCSS

CODE = "scss-font-display-missing"


def run_check(path, autofix=False, bundles=()):
    manifest_data = {
        "filename": str(path),
        "filename_short": path.name,
        "data_section": "assets",
        "bundles": list(bundles),
    }
    checker = ChecksOdooModuleSCSS([manifest_data], "module", {CODE}, set(), autofix=autofix)
    checker.check_scss_font_display_missing()
    return checker.checks_errors


def scss(tmp_path, content):
    path = tmp_path / "fonts.scss"
    path.write_bytes(content.encode("UTF-8"))
    return path


def test_report_bundles_are_skipped(tmp_path):
    path = scss(tmp_path, '@font-face {\n    src: url("a.ttf");\n}\n')
    assert not run_check(path, autofix=True, bundles=["web.report_assets_pdf"])
    assert "font-display" not in path.read_text()


def test_frontend_bundle_gets_the_declaration(tmp_path):
    path = scss(tmp_path, '@font-face {\n    src: url("a.ttf");\n}\n')
    assert len(run_check(path, autofix=True, bundles=["web.assets_frontend"])) == 1
    assert '    src: url("a.ttf");\n    font-display: swap;\n}' in path.read_text()


def test_one_line_face_gets_the_declaration_in_the_same_line(tmp_path):
    path = scss(tmp_path, '@font-face { src: url("a.woff2") format("woff2") }\n')
    run_check(path, autofix=True)
    assert path.read_text() == '@font-face { src: url("a.woff2") format("woff2"); font-display: swap; }\n'


@pytest.mark.parametrize("declaration", ["font-display: swap;", "font-display:optional;", "FONT-DISPLAY : block;"])
def test_face_with_font_display_is_not_reported(tmp_path, declaration):
    path = scss(tmp_path, '@font-face {\n    src: url("a.woff2");\n    %s\n}\n' % declaration)
    assert not run_check(path)


def test_line_endings_are_kept(tmp_path):
    path = scss(tmp_path, '@font-face {\r\n    src: url("a.woff2");\r\n}\r\n')
    run_check(path, autofix=True)
    content = path.read_bytes()
    assert content.count(b"\r\n") == content.count(b"\n") == 4


def test_multiline_src_does_not_change_the_indentation(tmp_path):
    path = scss(tmp_path, '@font-face {\n    src: url("a.eot"),\n         url("a.woff2");\n}\n')
    run_check(path, autofix=True)
    assert path.read_text().endswith('         url("a.woff2");\n    font-display: swap;\n}\n')


def test_trailing_comment_stays_with_its_declaration(tmp_path):
    path = scss(tmp_path, '@font-face {\n    src: url("a.woff2"); // main\n}\n')
    run_check(path, autofix=True)
    assert path.read_text() == '@font-face {\n    src: url("a.woff2"); // main\n    font-display: swap;\n}\n'


def test_icon_font_is_reported_but_not_autofixed(tmp_path):
    content = '@font-face {\n    font-family: "FontAwesome";\n    src: url("a.woff2");\n}\n'
    path = scss(tmp_path, content)
    assert len(run_check(path, autofix=True)) == 1
    assert path.read_text() == content
