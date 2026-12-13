#!/usr/bin/env python3
import ast
import glob
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from colorama import init as colorama_init

from oca_pre_commit_hooks import checks_odoo_module_csv, checks_odoo_module_scss, checks_odoo_module_xml, utils
from oca_pre_commit_hooks.base_checker import BaseChecker

colorama_init(autoreset=True)

DFTL_README_TMPL_URL = "https://github.com/OCA/maintainer-tools/blob/master/template/module/README.rst"  # noqa: B950
DFTL_README_FILES = ["README.md", "README.txt", "README.rst"]
DFTL_MANIFEST_DATA_KEYS = ["data", "demo", "demo_xml", "init_xml", "qweb", "test", "update_xml"]
MANIFEST_NAMES = ("__openerp__.py", "__manifest__.py")
MANIFEST_DATA_DIRS = [
    "data",
    "datas",
    "demo",
    "demos",
    "report",
    "reports",
    "security",
    "template",
    "templates",
    "view",
    "views",
    "wizard",
    "wizards",
]
MANIFEST_DATA_EXTS = [
    ".csv",
    ".xml",
]
MAX_WEBLATE_NAME_LENGTH = 90
DATA_MANUAL_KEY = "oca_data_manual"
BLUE_PILL = "\033[94m🔵\033[0m"
RED_PILL = "\033[91m🔴\033[0m"


class ChecksOdooModule(BaseChecker):
    def __init__(
        self, manifest_path, enable, disable, changed=None, verbose=True, autofix=False, xml_attributes_order=None
    ):
        super().__init__(enable, disable, autofix=autofix, module_version=utils.manifest_version(manifest_path))
        self.xml_attributes_order = xml_attributes_order
        if not os.path.isfile(manifest_path) or os.path.basename(manifest_path) not in MANIFEST_NAMES:
            raise UserWarning(  # pragma: no cover
                f"Not valid manifest file name {manifest_path} file expected {MANIFEST_NAMES}"
            )
        self.manifest_path = manifest_path
        self.changed = changed if changed is not None else []
        self.verbose = verbose
        self.odoo_addon_path = os.path.dirname(self.manifest_path)
        self.manifest_top_path = utils.top_path(self.odoo_addon_path)
        self.odoo_addon_name = os.path.basename(self.odoo_addon_path)
        self.error = ""
        self.manifest_dict = self._manifest2dict()
        self.is_module_installable = self._is_installable()
        self.assets_bundles = defaultdict(set)
        self.manifest_referenced_files = self._referenced_files_by_extension()
        self.checks_errors = []

    def _manifest2dict(self):
        if not os.path.isfile(os.path.join(self.odoo_addon_path, "__init__.py")):
            if self.verbose:
                print(f"[bold]{self.manifest_path}[/bold]: missing `__init__.py` file")
            return {}
        with open(self.manifest_path, encoding="UTF-8") as f_manifest:
            try:
                return ast.literal_eval(f_manifest.read())
            # Using same way than odoo
            except BaseException:  # pylint: disable=broad-except
                # Not use "exception error" string because it return mutable memory numbers
                self.error = "manifest malformed"
        return {}

    def _is_installable(self):
        return self.manifest_dict and self.manifest_dict.get("installable", True)

    def _glob_expr2filenames(self, data_section):
        """Support new way of odoo to add assets
        e.g. odoo/addons/spreadsheet_dashboard/__manifest__.py
        "assets": {
            "web.assets_backend": [
                "spreadsheet_dashboard/static/src/assets/**/*.js"

        It will return the following format:
            ['static/src/assets/path1/file1.js']
        Only if the module is the same.
        A leading "/" is accepted by odoo, e.g. "/spreadsheet_dashboard/static/src/assets/**/*.js"
        """
        fnames = []
        data_section_value = self.manifest_dict.get(data_section)
        if isinstance(data_section_value, dict):
            fname_glob_lists = list(self.manifest_dict[data_section].items())
        elif isinstance(data_section_value, list):
            fname_glob_lists = [(None, data_section_value)]
        else:
            fname_glob_lists = []
        for bundle, fname_glob_list in fname_glob_lists:
            for fname_glob in fname_glob_list:
                if not isinstance(fname_glob, str):
                    continue
                if data_section == "assets":
                    # Odoo ignores the empty parts of the path, so "/module/static/src/js/*" is the same asset
                    # as "module/static/src/js/*" (odoo/addons/base/models/ir_asset.py `_get_paths`).
                    # glob would search the first one from the filesystem root and never find the files
                    fname_glob = fname_glob.lstrip("/")
                    if not fname_glob:
                        continue
                if data_section == "qweb":
                    fname_glob = os.path.join(os.path.basename(self.odoo_addon_path), fname_glob)
                with utils.chdir(os.path.dirname(self.odoo_addon_path)):
                    for fname in glob.glob(fname_glob):
                        if fname.split(os.sep, 1)[0] != self.odoo_addon_name:
                            # Another module, including one whose name starts with this module's name
                            continue
                        fname = os.path.relpath(fname, os.path.basename(self.odoo_addon_path))
                        fnames.append(fname)
                        if data_section == "assets" and bundle:
                            self.assets_bundles[fname].add(bundle)
        return fnames

    def _referenced_files_by_extension(self):
        ext_referenced_files = defaultdict(list)
        for data_section in DFTL_MANIFEST_DATA_KEYS + ["assets", "po"]:
            if data_section in ["assets", "qweb"]:
                # support glob expression
                manifest_fnames = self._glob_expr2filenames(data_section)
            elif data_section == "po":
                # The i18n[_extra]/*.po[t] files are not defined in the manifest
                manifest_fnames = glob.glob(os.path.join(self.odoo_addon_path, "i18n*", "*.po")) + glob.glob(
                    os.path.join(self.odoo_addon_path, "i18n*", "*.pot")
                )
            else:
                manifest_fnames = self.manifest_dict.get(data_section) or []
            for fname in manifest_fnames:
                fname_path = os.path.join(self.odoo_addon_path, fname)
                value = {
                    "filename": fname_path,
                    "filename_short": os.path.relpath(fname_path, self.manifest_top_path),
                    "data_section": data_section,
                }
                if data_section == "assets":
                    # Every bundle of the manifest that lists the file: the same file can be in several
                    value["bundles"] = sorted(self.assets_bundles.get(fname, ()))
                ext = os.path.splitext(fname)[1].lower()
                if value in ext_referenced_files[ext]:
                    # Duplicated files will be skipped in order to avoid detecting duplicated xmlids
                    # pylint will take care about this check error
                    continue
                ext_referenced_files[ext].append(value)
        return ext_referenced_files

    @utils.only_required_for_checks("manifest-syntax-error")
    def check_manifest(self):
        """* Check manifest-syntax-error
        Check if the manifest file has syntax error
        """
        if not self.manifest_dict:
            manifest_path_short = os.path.relpath(self.manifest_path, self.manifest_top_path)
            self.register_error(
                code="manifest-syntax-error",
                message="Manifest could not be loaded",
                info=self.error,
                filepath=manifest_path_short,
                line=1,
            )

    @utils.only_required_for_installable()
    @utils.only_required_for_checks("weblate-component-too-long")
    def check_component_name_too_long(self):
        """* Check weblate-component-too-long
        Check if the component is too long
        Weblate have 100 characters limit for repository name + Odoo Version + module name
        e.g. The following module:
            https://github.com/OCA/account-financial-reporting/tree/18.0/account_tax_balance
        Generates the following component:
            account-financial-reporting-18.0-account_tax_balance
        """
        manifest_path_short = os.path.relpath(self.manifest_path, self.manifest_top_path)
        repo_name = utils.repo_name(self.manifest_top_path)
        weblate_component_name = f"{repo_name}-00.0-{self.odoo_addon_name}"
        component_length = len(weblate_component_name)
        if component_length <= MAX_WEBLATE_NAME_LENGTH:
            return
        self.register_error(
            code="weblate-component-too-long",
            message="Repo Name + Odoo version + Module name is too long for weblate component",
            info=f"'{weblate_component_name}' size {component_length} is longer than {MAX_WEBLATE_NAME_LENGTH} characters",
            filepath=manifest_path_short,
            line=1,
        )

    @staticmethod
    def _get_module_data_files(module_root_path):
        module_root_path_obj = Path(module_root_path).resolve()
        fnames = set()
        for subpath_obj in module_root_path_obj.rglob("*"):
            parts = subpath_obj.relative_to(module_root_path_obj).parts
            if (
                not subpath_obj.is_file()  # is file
                or len(parts) != 2  # only depth 2
                or parts[0].lower() not in MANIFEST_DATA_DIRS  # only valid dir
                or subpath_obj.suffix.lower() not in MANIFEST_DATA_EXTS  # only valid ext
            ):
                continue
            fnames.add(subpath_obj.relative_to(module_root_path_obj).as_posix())
        return fnames

    @utils.only_required_for_installable()
    @utils.only_required_for_checks("file-not-used")
    def check_file_not_used(self):
        """* Check file-not-used
        Check if there is a file created but not referenced from __manifest__.py
        """
        manifest_files = set()
        for _ext, manifest_referenced_files in self.manifest_referenced_files.items():
            for manifest_referenced_file in manifest_referenced_files:
                filename_obj = Path(manifest_referenced_file["filename"]).resolve()
                manifest_files.add(filename_obj.relative_to(self.odoo_addon_path).as_posix())
        addon_files = self._get_module_data_files(self.odoo_addon_path)
        manifest_path_short = os.path.relpath(self.manifest_path, self.manifest_top_path)
        manual_files = self.manifest_dict.get(DATA_MANUAL_KEY) or []
        for file_not_used in addon_files - manifest_files:
            if file_not_used in manual_files:
                # Ignore data files imported manually
                # e.g. Imported from "post_init_hook" script instead of __manifest__.py "data" key
                continue
            file_not_used_short = os.path.join(self.odoo_addon_name, file_not_used)
            self.register_error(
                code="file-not-used",
                message=f'File "{file_not_used_short}" is not referenced in the manifest.',
                info=(
                    f"{RED_PILL} If it is loaded from another source (e.g. a post_init_hook script),"
                    " just add it under the section "
                    f'"{DATA_MANUAL_KEY}": ["{file_not_used}",] to be considered. '
                    f"{BLUE_PILL} Otherwise, you might want to remove it."
                ),
                filepath=manifest_path_short,
                line=1,
            )

    @utils.only_required_for_installable()
    @utils.only_required_for_checks("prefer-readme-rst")
    def check_readme(self):
        """* Check prefer-readme-rst
        Check if the module has README.md file to prefer README.rst file
        """
        if self.is_message_enabled("prefer-readme-rst"):
            readme_md = Path(self.odoo_addon_path) / "README.md"
            if readme_md.is_file():
                manifest_path_short = readme_md.relative_to(self.manifest_top_path)
                self.register_error(
                    code="prefer-readme-rst",
                    message="Prefer README.rst instead of README.md",
                    info=self.error,
                    filepath=str(manifest_path_short),
                    line=1,
                )
                if self.autofix:
                    subprocess.check_output(
                        ["git", "mv", str(manifest_path_short), str(manifest_path_short.with_suffix(".rst"))],
                        cwd=self.manifest_top_path,
                        stderr=subprocess.STDOUT,
                    )

    @utils.only_required_for_installable()
    def check_xml(self):
        manifest_datas = self.manifest_referenced_files[".xml"]
        if not manifest_datas:
            return
        checks_obj = checks_odoo_module_xml.ChecksOdooModuleXML(
            manifest_datas,
            self.odoo_addon_name,
            self.enable,
            self.disable,
            module_version=self.module_version,
            autofix=self.autofix,
            xml_attributes_order=self.xml_attributes_order,
        )
        for check_meth in utils.getattr_checks(checks_obj):
            check_meth()
        self.checks_errors.extend(checks_obj.checks_errors)

    @utils.only_required_for_installable()
    def check_csv(self):
        manifest_datas = self.manifest_referenced_files[".csv"]
        if not manifest_datas:  # pragma: no cover
            return
        checks_obj = checks_odoo_module_csv.ChecksOdooModuleCSV(
            manifest_datas, self.odoo_addon_name, self.enable, self.disable
        )
        for check_meth in utils.getattr_checks(checks_obj):
            check_meth()
        self.checks_errors.extend(checks_obj.checks_errors)

    @utils.only_required_for_installable()
    def check_scss(self):
        manifest_datas = self.manifest_referenced_files[".scss"] + self.manifest_referenced_files[".css"]
        if not manifest_datas:
            return
        checks_obj = checks_odoo_module_scss.ChecksOdooModuleSCSS(
            manifest_datas,
            self.odoo_addon_name,
            self.enable,
            self.disable,
            module_version=self.module_version,
            autofix=self.autofix,
        )
        for check_meth in utils.getattr_checks(checks_obj):
            check_meth()
        self.checks_errors.extend(checks_obj.checks_errors)


def lookup_manifest_paths(filenames_or_modules):
    """Look for manifest path for "filenames_or_modules" paths
    walking up in parent paths
    Return a dictionary with {manifest_path: filename_or_module} items
    """
    odoo_module_files_changed = defaultdict(set)
    # Sorted in order to re-use the LRU cached values as possible before to fill maxsize
    # Ordered paths will have common ancestors closed to next item
    for filename_or_module in sorted(filenames_or_modules):
        filename_or_module = utils.full_norm_path(filename_or_module)
        directory_path = (
            os.path.dirname(filename_or_module) if os.path.isfile(filename_or_module) else filename_or_module
        )
        manifest_path = utils.walk_up(directory_path, MANIFEST_NAMES, utils.top_path(directory_path))
        odoo_module_files_changed[manifest_path].add(filename_or_module)
    return odoo_module_files_changed


def run(
    files_or_modules,
    enable=None,
    disable=None,
    no_verbose=False,
    no_exit=False,
    list_msgs=False,
    autofix=False,
    xml_attributes_order=None,
):
    if list_msgs:
        _, checks_docstring = utils.get_checks_docstring(
            [
                ChecksOdooModule,
                checks_odoo_module_csv.ChecksOdooModuleCSV,
                checks_odoo_module_scss.ChecksOdooModuleSCSS,
                checks_odoo_module_xml.ChecksOdooModuleXML,
            ]
        )
        if not no_verbose:
            print("Emittable messages with the current interpreter:", end="")
            print(checks_docstring)
        if no_exit:
            return checks_docstring
        sys.exit(0)

    all_check_errors = []
    # TODO: Add unnitest to check files filtered from pre-commit by hook
    # Uncommet to check what files sent pre-commit
    # open("/tmp/borrar.txt", "w").write(f"{len(files_or_modules)}\n{files_or_modules}")
    if enable is None:
        enable = set()
    if disable is None:
        disable = set()
    exit_status = 0
    for manifest_path, changed in lookup_manifest_paths(files_or_modules).items():
        if not manifest_path:
            continue
        checks_obj = ChecksOdooModule(
            os.path.realpath(manifest_path),
            enable,
            disable,
            changed=changed,
            verbose=not no_verbose,
            autofix=autofix,
            xml_attributes_order=xml_attributes_order,
        )
        for check in utils.getattr_checks(checks_obj):
            check()
        if checks_obj.checks_errors:
            all_check_errors.extend(checks_obj.checks_errors)
            exit_status = 1
    # Sort errors by filepath, line, column and code
    all_check_errors.sort()
    # Print errors
    if not no_verbose:
        for error in all_check_errors:
            print(error)
            print("")
    if no_exit:
        return all_check_errors
    sys.exit(exit_status)


def main(**kwargs):
    return run(**kwargs)


if __name__ == "__main__":
    main()
