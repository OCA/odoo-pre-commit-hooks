import pytest

from oca_pre_commit_hooks.checks_odoo_module import ChecksOdooModule


def make_module(tmp_path, assets, qweb=None, siblings=()):
    (tmp_path / ".git").mkdir()
    for name in ("test_module", *siblings):
        module = tmp_path / name
        (module / "static/src/js").mkdir(parents=True)
        (module / "static/src/js/viewer.xml").write_text("<templates/>\n")
        (module / "static/src/js/viewer.js").write_text("// viewer\n")
        (module / "__init__.py").write_text("")
        manifest = {"name": "Test", "version": "17.0.1.0.0", "assets": assets if name == "test_module" else {}}
        if qweb is not None and name == "test_module":
            manifest["qweb"] = qweb
        (module / "__manifest__.py").write_text(repr(manifest))
    return tmp_path / "test_module" / "__manifest__.py"


def referenced(manifest_path):
    checker = ChecksOdooModule(str(manifest_path), set(), set(), verbose=False)
    return {
        ext: sorted(item["filename_short"] for item in items)
        for ext, items in checker.manifest_referenced_files.items()
        if ext in (".xml", ".js")
    }


@pytest.mark.parametrize("prefix", ["", "/", "//"])
def test_asset_glob_is_found_with_or_without_leading_slash(tmp_path, prefix):
    manifest = make_module(tmp_path, {"web.assets_backend": [prefix + "test_module/static/src/js/*"]})
    assert referenced(manifest) == {
        ".js": ["test_module/static/src/js/viewer.js"],
        ".xml": ["test_module/static/src/js/viewer.xml"],
    }


def test_asset_with_leading_slash_keeps_its_bundle(tmp_path):
    manifest = make_module(tmp_path, {"web.assets_backend": ["/test_module/static/src/js/*"]})
    checker = ChecksOdooModule(str(manifest), set(), set(), verbose=False)
    assert checker.assets_bundles["static/src/js/viewer.xml"] == {"web.assets_backend"}


@pytest.mark.parametrize("pattern", ["", "/", "///", "//cdn.example.com/x.js", "http://a/b.js", "/web/content/42"])
def test_not_a_path_of_the_module_is_skipped(tmp_path, pattern):
    manifest = make_module(tmp_path, {"web.assets_backend": [pattern]})
    assert referenced(manifest) == {}


@pytest.mark.parametrize("prefix", ["", "/"])
def test_module_whose_name_starts_with_this_module_name_is_skipped(tmp_path, prefix):
    manifest = make_module(
        tmp_path,
        {"web.assets_backend": [prefix + "test_module_extra/static/src/js/*"]},
        siblings=("test_module_extra",),
    )
    assert referenced(manifest) == {}


def test_qweb_with_leading_slash_is_not_changed(tmp_path):
    # Odoo (<= 14.0) joins the pattern with the module path, so a leading slash discards the module there
    manifest = make_module(tmp_path, {}, qweb=["/static/src/js/*.xml"])
    assert referenced(manifest) == {}
