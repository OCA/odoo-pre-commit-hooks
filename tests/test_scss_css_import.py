import pytest

from oca_pre_commit_hooks.checks_odoo_module_scss import ChecksOdooModuleSCSS

CODE = "scss-css-import"


def run_check(tmp_path, content, name="imports.scss", messages=False):
    path = tmp_path / name
    path.write_bytes(content.encode("UTF-8"))
    manifest_data = {"filename": str(path), "filename_short": path.name, "data_section": "assets"}
    checker = ChecksOdooModuleSCSS([manifest_data], "module", {CODE}, set())
    checker.check_scss_css_import()
    if messages:
        return [error.message for error in checker.checks_errors]
    return [error.position.line for error in checker.checks_errors]


@pytest.mark.parametrize(
    "line",
    [
        "@import url('https://fonts.googleapis.com/css?family=Barlow');",
        '@import url("/module/static/a.css");',
        '@import "//fonts.example.com/a.css";',
        '@import "https://fonts.example.com/a";',
        '@import "legacy.css";',
        "@import 'legacy.css' screen;",
    ],
)
def test_css_import_is_reported(tmp_path, line):
    assert run_check(tmp_path, f"\n{line}\n") == [2]


@pytest.mark.parametrize(
    "line",
    [
        '@import "variables";',
        '@import "mixins", "functions";',
        "@import 'partials/colors';",
        '// @import url("https://fonts.googleapis.com/css?family=Commented");',
        '/* @import "legacy.css"; */',
    ],
)
def test_sass_partial_and_comments_are_not_reported(tmp_path, line):
    assert not run_check(tmp_path, f"{line}\n")


def test_missing_file_is_skipped(tmp_path):
    manifest_data = {
        "filename": str(tmp_path / "missing.scss"),
        "filename_short": "missing.scss",
        "data_section": "assets",
    }
    checker = ChecksOdooModuleSCSS([manifest_data], "module", {CODE}, set())
    checker.check_scss_css_import()
    assert not checker.checks_errors


@pytest.mark.parametrize(
    "line",
    [
        '@import "a.css", "b";',
        '@import "a", "http://x.example/b";',
        '@import "x", url(y.css);',
        '@import"a.css";',
        '@import "a.css?v=1";',
    ],
)
def test_every_item_of_a_list_is_checked(tmp_path, line):
    assert run_check(tmp_path, f"{line}\n") == [1]


def test_two_imports_in_one_line_are_two_errors(tmp_path):
    assert run_check(tmp_path, '@import url(a.css); @import "b.css";\n') == [1, 1]


def test_semicolon_inside_the_url_does_not_cut_the_message(tmp_path):
    line = '@import url("https://fonts.googleapis.com/css2?family=Roboto:wght@400;700&display=swap");'
    messages = run_check(tmp_path, f"{line}\n", messages=True)
    assert len(messages) == 1
    assert "wght@400;700&display=swap" in messages[0]


def test_url_is_left_to_the_browser_and_a_quoted_css_is_dropped_by_odoo(tmp_path):
    content = '@import url("a.css");\n@import "b.css";\n'
    first, second = run_check(tmp_path, content, messages=True)
    assert "resolved by the browser" in first
    assert "dropped by Odoo" in second


def test_quoted_import_of_a_css_file_is_resolved_by_the_browser(tmp_path):
    (message,) = run_check(tmp_path, '@import "b.css";\n', name="plain.css", messages=True)
    assert "resolved by the browser" in message
