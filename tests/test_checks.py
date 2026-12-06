# pylint: disable=duplicate-code,useless-suppression
import glob
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import oca_pre_commit_hooks

# Import the submodules explicitly to bind them as package attributes since
# the package __init__ does not import them and the attribute accesses below
# would otherwise depend on the import side effects of other test modules
import oca_pre_commit_hooks.checks_odoo_module
import oca_pre_commit_hooks.checks_odoo_module_csv
import oca_pre_commit_hooks.checks_odoo_module_fixit
import oca_pre_commit_hooks.checks_odoo_module_scss
import oca_pre_commit_hooks.checks_odoo_module_xml
import oca_pre_commit_hooks.cli
import oca_pre_commit_hooks.cli_fixit
import oca_pre_commit_hooks.global_parser
from . import common

ALL_CHECK_CLASS = [
    oca_pre_commit_hooks.checks_odoo_module.ChecksOdooModule,
    oca_pre_commit_hooks.checks_odoo_module_fixit.ChecksOdooModuleFixit,
    oca_pre_commit_hooks.checks_odoo_module_csv.ChecksOdooModuleCSV,
    oca_pre_commit_hooks.checks_odoo_module_scss.ChecksOdooModuleSCSS,
    oca_pre_commit_hooks.checks_odoo_module_xml.ChecksOdooModuleXML,
]


EXPECTED_ERRORS = {
    "csv-duplicate-record-id": 1,
    "csv-syntax-error": 1,
    "field-string-redundant": 30,
    "file-not-used": 1,
    "manifest-superfluous-key": 3,
    "manifest-syntax-error": 2,
    "prefer-env-translation": 39,
    "prefer-readme-rst": 1,
    "scss-css-import": 4,
    "scss-font-display-missing": 4,
    "scss-font-legacy-format": 2,
    "unused-logger": 1,
    "use-header-comments": 1,
    "weblate-component-too-long": 1,
    "xml-create-user-wo-reset-password": 1,
    "xml-dangerous-qweb-replace-low-priority": 9,
    "xml-deprecated-data-node": 8,
    "xml-deprecated-openerp-node": 4,
    "xml-deprecated-qweb-directive-15": 4,
    "xml-deprecated-qweb-directive": 2,
    "xml-deprecated-res-groups-category-id": 4,
    "xml-deprecated-tree-attribute": 3,
    "xml-duplicate-fields": 3,
    "xml-duplicate-record-id": 2,
    "xml-img-without-size": 4,
    "xml-invisible-in-list-view": 7,
    "xml-not-valid-char-link": 2,
    "xml-redundant-module-name": 3,
    "xml-syntax-error": 2,
    "xml-view-dangerous-replace-low-priority": 7,
    "xml-xpath-translatable-item": 4,
    "xml-oe-structure-missing-id": 6,
    "xml-record-missing-id": 2,
    "xml-duplicate-template-id": 9,
    "xml-header-missing": 2,
    "xml-header-wrong": 18,
    "xml-tag-position": 612,
    "xml-deprecated-oe-chatter": 1,
    "xml-field-bool-without-eval": 2,
    "xml-field-numeric-without-eval": 7,
}


class TestChecks(common.ChecksCommon):
    def setup_method(self, method):
        super().setup_method(method)
        self.file_paths = glob.glob(os.path.join(self.test_repo_path, "*", "__openerp__.py")) + glob.glob(
            os.path.join(self.test_repo_path, "*", "__manifest__.py")
        )
        self.expected_errors = EXPECTED_ERRORS.copy()

    def checks_run(self, *args, **kwargs):
        result = oca_pre_commit_hooks.checks_odoo_module.run(*args, **kwargs)
        result += oca_pre_commit_hooks.checks_odoo_module_fixit.run(*args, **kwargs)
        return result

    def checks_cli_main(self, *args, **kwargs):
        result = oca_pre_commit_hooks.cli.main(*args, **kwargs)
        result2 = oca_pre_commit_hooks.cli_fixit.main(*args, **kwargs)
        return result + result2

    @pytest.mark.parametrize("check2disable", EXPECTED_ERRORS)
    def test_checks_disable_one_by_one_with_random_cli_env_conf(self, check2disable):
        self._test_checks_disable_one_by_one_with_random_cli_env_conf(check2disable)

    @pytest.mark.parametrize("check2enable", EXPECTED_ERRORS)
    def test_checks_enable_one_by_one_with_random_cli_env_conf(self, check2enable):
        self._test_checks_enable_one_by_one_with_random_cli_env_conf(check2enable)

    @pytest.mark.skipif(
        not os.getenv("BUILD_README"),
        reason="BUILD_README environment variable not enabled",
    )
    def test_build_docstring(self):
        # Run "tox -e update-readme"
        # Why this here?
        # The unittest are isolated using "tox" virtualenv with all test-requirements installed
        # and latest dev version of the package instead of using the
        # already installed in the OS (without latest dev changes)
        # and we do not have way to evaluate all checks are evaluated and documented from another side
        # Feel free to migrate to better place this non-standard section of the code
        checks_found, checks_docstring = oca_pre_commit_hooks.utils.get_checks_docstring(ALL_CHECK_CLASS)

        readme_path = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "README.md")
        with open(readme_path, encoding="UTF-8") as f_readme:
            readme_content = f_readme.read()

        checks_docstring = f"# Checks\n{checks_docstring}"
        new_readme = self.re_replace(
            "[//]: # (start-checks)",
            "[//]: # (end-checks)",
            checks_docstring,
            readme_content,
        )

        # Find a better way to get the --help string
        # COLUMNS is fixed to avoid argparse wrapping at different widths depending on the terminal,
        # which would produce a non-deterministic README (words split mid-token across runs).
        help_env = {**os.environ, "COLUMNS": "1200"}
        help_content = subprocess.check_output(
            ["oca-checks-odoo-module", "--help"],
            stderr=subprocess.STDOUT,
            env=help_env,
        ).decode(sys.stdout.encoding)
        help_content = f"# Help\n```bash\n{help_content}\n```"
        # remove extra spaces
        help_content = re.sub(r"\n(      )+", " ", help_content)
        help_content = re.sub(r"( )+", " ", help_content)
        new_readme = self.re_replace("[//]: # (start-help)", "[//]: # (end-help)", help_content, new_readme)

        all_check_errors = self.checks_run(sorted(self.file_paths), no_exit=True, no_verbose=False)
        all_check_errors_by_code = self.get_grouped_errors(all_check_errors)

        version = oca_pre_commit_hooks.__version__
        check_example_content = ""
        ansi_re = re.compile(
            r"""
            \x1B  # ESC
            (?:   # 7-bit C1 Fe (except CSI)
                [@-Z\\-_]
            |     # or [ for CSI, followed by control sequences
                \[
                [0-?]*  # Parameter bytes
                [ -/]*  # Intermediate bytes
                [@-~]   # Final byte
            )
            """,
            re.VERBOSE,
        )
        ext2url = re.compile(r"(\.\w+):(\d+):\d*:?", re.VERBOSE)
        for code in sorted(all_check_errors_by_code):
            check_example_content += f"\n\n * {code}\n"
            for check_error in sorted(all_check_errors_by_code[code])[:3]:
                msg = ansi_re.sub("", str(check_error))
                msg = msg.replace("\n", " ").replace(f" {code} ", " ")
                msg = ext2url.sub(r"\1#L\2", msg, count=1)
                check_example_content += (
                    f"\n    - https://github.com/OCA/odoo-pre-commit-hooks/blob/v{version}/test_repo/{msg}"
                )
        check_example_content = f"# Examples\n{check_example_content}"
        new_readme = self.re_replace(
            "[//]: # (start-example)",
            "[//]: # (end-example)",
            check_example_content,
            new_readme,
        )
        with open(readme_path, "w", encoding="UTF-8") as f_readme:
            f_readme.write(new_readme)
        assert (
            readme_content == new_readme
        ), "The README was updated! Don't panic only failing for CI purposes. Run the same test again."
        assert not set(self.expected_errors) - checks_found, "Missing docstring of checks tested"

    def test_non_exists_path(self):
        all_check_errors = self.checks_run(["/tmp/no_exists"], no_exit=True, no_verbose=False)
        assert not all_check_errors

    def test_autofix(self):
        # Before autofix
        fname_wo_header = os.path.join(self.test_repo_path, "broken_module", "xml_wo_header.xml")
        with open(fname_wo_header, "rb") as f_wo_header:
            content = f_wo_header.read()
        assert not content.strip().startswith(b"<?xml version="), "The XML header was previously added"

        fname_scss_fonts = os.path.join(self.test_repo_path, "odoo18_module", "static", "src", "scss", "fonts.scss")
        with open(fname_scss_fonts, "rb") as f_scss_fonts:
            content = f_scss_fonts.read()
        assert b"sibling.ttf" in content, "The font with a woff2 next to it was previously fixed"

        fname_wrong_header = os.path.join(self.test_repo_path, "broken_module", "model_view.xml")
        with open(fname_wrong_header, "rb") as f_wrong_header:
            content = f_wrong_header.read()
        assert not content.strip().startswith(
            oca_pre_commit_hooks.checks_odoo_module_xml.XML_HEADER_EXPECTED
        ), "The XML wrong header was previously fixed"

        fname_wrong_xmlid_order = os.path.join(self.test_repo_path, "broken_module", "model_view_odoo2.xml")
        with open(fname_wrong_xmlid_order, "rb") as f_wrong_xmlid_order:
            content = f_wrong_xmlid_order.read()
        assert (
            b'<record model="ir.ui.view" id="view_ir_config_search">' in content
        ), "The XML wrong xmlid order was previously fixed"
        assert (
            b"<menuitem name=\"Root\" id='broken_module.menu_root' />" in content
        ), "The XML wrong xmlid order and redundant module name was previously fixed"
        assert (
            b"<menuitem name=\"Root 2\"\n        id='broken_module.menu_root2'" in content
        ), "The XML wrong xmlid order and redundant module name was previously fixed"

        fname_wrong_xml_eval = os.path.join(self.test_repo_path, "broken_module", "demo", "duplicated_id_demo.xml")
        with open(fname_wrong_xml_eval, "rb") as f_wrong_xml_eval:
            content = f_wrong_xml_eval.read()
        assert b'<field name="active">True</field>' in content, "The XML eval was previously fixed"
        assert b'<field name="sequence">1</field>' in content, "The XML eval was previously fixed"
        assert b'<field name="amount">1.08</field>' in content, "The XML eval was previously fixed"
        assert b'<field name="phone">4777777777</field>' in content, "The XML eval was previously fixed"
        assert b'<field name="priority">-1</field>' in content, "The XML eval was not fixed"

        fname_redundant_module_name = os.path.join(self.test_repo_path, "broken_module", "model_view2.xml")
        with open(fname_redundant_module_name, "rb") as f_redundant_module_name:
            content = f_redundant_module_name.read()
        assert (
            b'<record id="broken_module.view_model_form2" model="ir.ui.view">' in content
        ), "The XML wrong redundant module name was previously fixed"
        assert (
            Path(self.test_repo_path) / "broken_module" / "README.md"
        ).is_file(), "The README.md file should exist before autofix"
        assert not (
            Path(self.test_repo_path) / "broken_module" / "README.rst"
        ).is_file(), "The README.rst file should not exist before autofix"

        template_xml = os.path.join(self.test_repo_path, "test_module", "website_templates.xml")
        with open(template_xml, "rb") as f_template_xml:
            content = f_template_xml.read()
        assert b'''<template
        name="test_module_widget"
        inherit_id="web.assets_backend"
        id="assets_backend"''' in content, "The XML wrong xmlid order was previously fixed"

        assert b"""<template
        name='test_module_widget_2'
        inherit_id="web.assets_backend"
        id='assets_backend_2'
    />""" in content, "The XML wrong xmlid order was previously fixed"

        template1_xml = os.path.join(self.test_repo_path, "broken_module", "template1.xml")
        with open(template1_xml, "rb") as f_template1:
            content_t1 = f_template1.read()
        # Test some combinations from the matrix before autofix
        assert (
            b'<template t-att-class="dynamic_class" id="test_tmpl_17" name="dummy">' in content_t1
        ), "The template dynamic class and id combination was previously fixed"
        assert (
            b'<span t-attf-class="dynamic_fclass" t-if="cond" name="dummy">Hello</span>' in content_t1
        ), "The span dynamic class and t-if combination was previously fixed"
        assert (
            b'<span t-attf-class="dynamic_fclass" id="span_id_19" name="dummy">Hello</span>' in content_t1
        ), "The span dynamic class and id combination was previously fixed"
        assert (
            b'<template t-att-id="dynamic_id" t-if="cond" name="dummy">' in content_t1
        ), "The template t-att-id and t-if combination was previously fixed"
        assert (
            b'<template class="my-class" t-att-id="dynamic_id" name="dummy">' in content_t1
        ), "The template class and t-att-id combination was previously fixed"
        assert (
            b'<span t-att-id="dynamic_id" t-if="cond" name="dummy">Hello</span>' in content_t1
        ), "The span t-att-id and t-if combination was previously fixed"
        assert (
            b'<span class="my-class" t-att-id="dynamic_id" name="dummy">Hello</span>' in content_t1
        ), "The span class and t-att-id combination was previously fixed"

        py_comment = os.path.join(self.test_repo_path, "eleven_module", "models.py")
        with open(py_comment, "rb") as f:
            content = f.read()

        assert b"""
# comment normal
# pylint: comment
# Copyright 2016 Vauxoo
# Copyright 2015 Vauxoo
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
# flake8: comment
# comment normal

""" in content, "The py Copyright was previously fixed"

        escaped_double_quotes = os.path.join(self.test_repo_path, "test_module", "model_view.xml")
        with open(escaped_double_quotes, "rb") as f:
            content = f.read()
        t_out = os.path.join(
            self.test_repo_path,
            "odoo18_module",
            "views",
            "deprecated_qweb_directives15.xml",
        )

        with open(t_out, "rb") as f:
            content = f.read()
        assert content.count(b"t-esc") > 1, "The deprecated t-esc was previously fixed"
        assert content.count(b"t-raw") > 1, "The deprecated t-raw was previously fixed"

        res_groups_19 = os.path.join(self.test_repo_path, "odoo19_module", "security", "res_groups.xml")
        with open(res_groups_19, "rb") as f:
            content = f.read()
        assert content.count(b'name="category_id"') == 4, "The deprecated category_id was previously fixed"

        res_groups_18 = os.path.join(self.test_repo_path, "odoo18_module", "views", "res_groups_category.xml")
        with open(res_groups_18, "rb") as f:
            content_18_before = f.read()

        res_groups_noupdate = os.path.join(self.test_repo_path, "odoo19_module", "security", "res_groups_noupdate.xml")
        with open(res_groups_noupdate, "rb") as f:
            content = f.read()
        assert b'name="category_id"' in content, "The deprecated category_id was previously fixed"

        self.checks_run(self.file_paths, autofix=True, no_exit=True, no_verbose=False)

        # After autofix
        with open(fname_wo_header, "rb") as f_wo_header:
            content = f_wo_header.read()
        assert content.strip().startswith(b"<?xml version="), "The XML header was not added"

        with open(fname_scss_fonts, "rb") as f_scss_fonts:
            content = f_scss_fonts.read()
        assert (
            b'url("/odoo18_module/static/src/font/sibling.woff2") format("woff2")' in content
        ), "The font with a woff2 next to it was not fixed"
        assert b"legacy.otf" in content, "The font without a woff2 next to it must not be touched"
        assert b"font-weight: 700;\n    font-display: swap;\n}" in content, "The font-display was not added"

        fname_report_fonts = os.path.join(
            self.test_repo_path, "odoo18_module", "static", "src", "scss", "report_fonts.scss"
        )
        with open(fname_report_fonts, "rb") as f_report_fonts:
            content = f_report_fonts.read()
        assert b"report.ttf" in content, "The font of a PDF report bundle must keep its format"

        with open(fname_wrong_header, "rb") as f_wrong_header:
            content = f_wrong_header.read()
        assert content.strip().startswith(
            oca_pre_commit_hooks.checks_odoo_module_xml.XML_HEADER_EXPECTED
        ), "The XML wrong header was not fixed"
        with open(fname_wrong_xmlid_order, "rb") as f_wrong_xmlid_order:
            content = f_wrong_xmlid_order.read()
        assert (
            b'<record id="view_ir_config_search" model="ir.ui.view">' in content
        ), "The XML wrong xmlid was not fixed"
        assert (
            b"<menuitem id='menu_root' name=\"Root\" />" in content
        ), "The XML wrong xmlid order and redundant module name was not fixed"
        assert (
            b"<menuitem id='menu_root2'\n        name=\"Root 2\"" in content
        ), "The XML wrong xmlid order multiline and redundant module name was not fixed"

        with open(fname_wrong_xml_eval, "rb") as f_wrong_xml_eval:
            content = f_wrong_xml_eval.read()
        assert b'<field name="active" eval="True" />' in content, "The XML eval was not fixed"
        assert b'<field name="sequence" eval="1" />' in content, "The XML eval was not fixed"
        assert b'<field name="priority" eval="-1" />' in content, "The XML eval was not fixed"
        assert (
            b'<field name="amount">1.08</field>' in content
        ), "The XML eval was not should be fixed for amount in that model"
        assert (
            b'<field name="phone">4777777777</field>' in content
        ), "The XML eval was not should be fixed for phone numbers"

        with open(fname_redundant_module_name, "rb") as f_redundant_module_name:
            content = f_redundant_module_name.read()
        assert (
            b'<record id="view_model_form2" model="ir.ui.view">' in content
        ), "The XML wrong redundant module name was not fixed"
        assert not (
            Path(self.test_repo_path) / "broken_module" / "README.md"
        ).is_file(), "The README.md file should not exist after autofix"
        assert (
            Path(self.test_repo_path) / "broken_module" / "README.rst"
        ).is_file(), "The README.rst file should exist after autofix"

        with open(template_xml, "rb") as f_template_xml:
            content = f_template_xml.read()
        assert b'''<template
        id="assets_backend"
        name="test_module_widget"
        inherit_id="web.assets_backend"''' in content, "The XML xmlid order was not fixed"
        assert b"""<template
        id='assets_backend_2'
        name='test_module_widget_2'
        inherit_id="web.assets_backend"
    />""" in content, "The XML xmlid order was not fixed"

        with open(template1_xml, "rb") as f_template1:
            content_t1 = f_template1.read()
        # Test some combinations from the matrix after autofix
        assert (
            b'<template id="test_tmpl_17" t-att-class="dynamic_class" name="dummy">' in content_t1
        ), "The template dynamic class and id combination was not fixed"
        assert (
            b'<span t-if="cond" t-attf-class="dynamic_fclass" name="dummy">Hello</span>' in content_t1
        ), "The span dynamic class and t-if combination was not fixed"
        assert (
            b'<span id="span_id_19" t-attf-class="dynamic_fclass" name="dummy">Hello</span>' in content_t1
        ), "The span dynamic class and id combination was not fixed"
        assert (
            b'<span t-if="cond" id="span_id_43" t-attf-class="dynamic_fclass" name="dummy">Hello</span>' in content_t1
        ), "The span dynamic class, id and t-if combination was not fixed"

        assert (
            b'<template t-if="cond" t-att-id="dynamic_id" name="dummy">' in content_t1
        ), "The template t-att-id and t-if combination was not fixed"
        assert (
            b'<template t-att-id="dynamic_id" class="my-class" name="dummy">' in content_t1
        ), "The template class and t-att-id combination was not fixed"
        assert (
            b'<span t-if="cond" t-att-id="dynamic_id" name="dummy">Hello</span>' in content_t1
        ), "The span t-att-id and t-if combination was not fixed"
        assert (
            b'<span t-att-id="dynamic_id" class="my-class" name="dummy">Hello</span>' in content_t1
        ), "The span class and t-att-id combination was not fixed"

        with open(py_comment, "rb") as f:
            content = f.read()
        assert b"""
# pylint: comment
# flake8: comment

""" in content, "The py Copyright was not fixed"

        with open(escaped_double_quotes, "rb") as f:
            content = f.read()

        with open(t_out, "rb") as f:
            content = f.read()
        # comments contain 1 valid deprecated
        assert content.count(b"t-esc") == 1, "The deprecated t-esc was not fixed"
        assert content.count(b"t-raw") == 1, "The deprecated t-esc was not fixed"

        with open(res_groups_19, "rb") as f:
            content = f.read()
        # Only the "category_id" of the "res.partner" record is kept
        assert content.count(b'name="category_id"') == 1, "The deprecated category_id was not fixed"
        assert b'<field name="category_id" eval="[(6, 0, [])]" />' in content, "A valid category_id was removed"

        with open(res_groups_18, "rb") as f:
            content = f.read()
        assert content == content_18_before, "The category_id was fixed for a version lower than 19.0"

        with open(res_groups_noupdate, "rb") as f:
            content = f.read()
        # A record inside `<data noupdate="1">` is reached and fixed like any other one
        assert b'name="category_id"' not in content, "The deprecated category_id was not fixed under noupdate"
        assert b'<data noupdate="1">' in content, "The noupdate data node was altered"

    def test_xml_attributes_order_custom(self):
        custom_order = oca_pre_commit_hooks.global_parser.parse_xml_attributes_order("[class], [id], [t-if]")
        all_check_errors = self.checks_run(
            self.file_paths,
            no_exit=True,
            no_verbose=True,
            xml_attributes_order=custom_order,
        )
        real_errors = self.get_grouped_errors(all_check_errors)
        assert "xml-tag-position" in real_errors
        assert real_errors["xml-tag-position"] != EXPECTED_ERRORS.get("xml-tag-position", 0)

    def test_xml_attributes_order_config(self):
        mp = pytest.MonkeyPatch()
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                config_path = os.path.join(tmp_dir, oca_pre_commit_hooks.global_parser.CONFIG_NAME)
                with open(config_path, "w", encoding="UTF-8") as f:
                    f.write("[MESSAGES_CONTROL]\nxml_attributes_order = [class], [id], [t-if]\n")
                mp.setattr(sys, "argv", ["", f"--config={config_path}"])
                parser = oca_pre_commit_hooks.global_parser.GlobalParser()
                args = parser.parse_args()
                assert args.xml_attributes_order == [["class"], ["id"], ["t-if"]]
        finally:
            mp.undo()
