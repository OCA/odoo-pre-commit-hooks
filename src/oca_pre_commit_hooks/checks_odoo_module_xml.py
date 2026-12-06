import os
import re
from collections import defaultdict, namedtuple
from copy import deepcopy
from typing import Dict, List

from lxml import etree
from packaging.version import Version

from oca_pre_commit_hooks import node_xml, utils
from oca_pre_commit_hooks.base_checker import BaseChecker

DFLT_DEPRECATED_TREE_ATTRS = ["colors", "fonts", "string"]
DFTL_MIN_PRIORITY = 99
XML_HEADER_EXPECTED = b'<?xml version="1.0" encoding="UTF-8" ?>'
XML_HEADER_RE = re.compile(rb"^<\?xml[^>]*\?>", re.IGNORECASE | re.MULTILINE)
NUMBER_RE = re.compile(r"^(?P<integer>[+-]?\d+)(?P<decimal>\.\d+)?$")


# Same as Odoo: https://github.com/odoo/odoo/commit/9cefa76988ff94c3d590c6631b604755114d0297
def _hasclass(context, *cls):
    """Checks if the context node has all the classes passed as arguments"""
    node_classes = set(context.context_node.attrib.get("class", "").split())
    return node_classes.issuperset(cls)


etree.FunctionNamespace(None)["hasclass"] = _hasclass

# Store the shortname for the XML File and one of its Elements
FileElementPair = namedtuple("FileElementPair", ["filename", "element"])


# `<img>` that the check skips because the picture cannot or need not state its size:
# - the PDF reports and the mails (no layout shift to avoid, the engine is not a browser)
# - the content that the website builder lets the user replace (a fixed size would constrain it)
IMG_REPORT_CALL_RE = re.compile(
    r"^(?:web\.)?(?:html_container|external_layout\w*|internal_layout|minimal_layout|basic_layout)$"
)
IMG_REPORT_INHERIT_RE = re.compile(r"(?:^|[._])(?:report|external_layout|internal_layout)")
IMG_REPORT_ID_RE = re.compile(r"(?:^|_)report(?:_|$)|^external_layout")
IMG_REPORT_PATH_RE = re.compile(r"(?:^|/)reports?/|(?:^|/)report[_.]")
IMG_MAIL_PATH_RE = re.compile(r"(?:^|[_/.-])(?:e?mail|mailing|digest)(?:[_/.-]|$)")
IMG_MAIL_REF_RE = re.compile(r"^(?:mail|mass_mailing)\.")
IMG_BUILDER_ID_RE = re.compile(r"^(?:s_|new_page_template)|snippet")
IMG_BUILDER_CLASSES = {"oe_structure", "o_editable"}
IMG_FIXED_SIZE_CLASS_RE = re.compile(r"(?<![\w-])o_image_\d+_(?:cover|contain|max)")
IMG_OUT_OF_FLOW_RE = re.compile(r"position\s*:\s*(?:absolute|fixed)")


class ChecksOdooModuleXML(BaseChecker):
    xpath_deprecated_data = etree.XPath("/odoo[count(./*) < 2]/data|/openerp[count(./*) < 2]/data")
    xpath_oe_structure_woid = etree.XPath(
        "//*[hasclass('oe_structure') and (not(@id) or not(contains(@id, 'oe_structure')))]"
    )
    # Add menuitem as record since that they have the same checks for now, maybe in the future separate them
    xpath_record = etree.XPath("/odoo//record | /openerp//record | /odoo//menuitem | /openerp//menuitem")
    xpath_view_arch_xml = etree.XPath("field[@name='arch' and @type='xml'][1]")
    xpath_ir_fields = etree.XPath("field[@name='name' or @name='user_id']")
    xpath_template = etree.XPath("/odoo//template|/openerp//template")
    xpath_view_replaces = etree.XPath(".//*[@position='replace'][1]")
    xpath_char_links = etree.XPath(".//link[@href]|.//script[@src]")
    xpath_view_priority = etree.XPath("field[@name='priority'][1]")
    xpath_field_name = etree.XPath("field[@name='name'][1]")
    xpath_record_fields_wname = etree.XPath("field[@name]")
    xpath_comment = etree.XPath("//comment()")
    xpath_openerp = etree.XPath("/openerp")
    xpath_xpath = etree.XPath("//xpath")
    xpath_oe_chatter = etree.XPath("//div[hasclass('oe_chatter')]")
    # An `<img>` of a QWeb template: it is the template that reserves the space of the image
    # while it loads, the style sheet cannot know the proportion of the picture
    xpath_report_names = etree.XPath("//record[@model='ir.actions.report']/field[@name='report_name']/text()")
    xpath_template_img = etree.XPath("/odoo//template//img[not(@position)] | /openerp//template//img[not(@position)]")
    # No `/openerp` variant: that root node predates Odoo 9 and the check only runs from 19.0 on
    xpath_res_groups_category = etree.XPath("/odoo//record[@model='res.groups']/field[@name='category_id']")

    # Fields using invisible="1" or invisible="True" inside list/tree views.
    # These should use column_invisible="True" instead (since Odoo 17).
    xpath_invisible_in_list = etree.XPath(
        './/list/field[@invisible="1" or @invisible="True"] | .//tree/field[@invisible="1" or @invisible="True"]'
    )

    tree_deprecate_attrs = {"string", "colors", "fonts"}
    xpath_tree_deprecated = etree.XPath(f".//tree[{'|'.join(f'@{a}' for a in tree_deprecate_attrs)}]")

    qweb_deprecated_directives = {
        "t-esc-options",
        "t-field-options",
        "t-raw-options",
    }
    qweb_deprecated_attrs = "|".join(f"@{d}" for d in qweb_deprecated_directives)
    xpath_qweb_deprecated = etree.XPath(
        f"/odoo//template//*[{qweb_deprecated_attrs}] | " f"/openerp//template//*[{qweb_deprecated_attrs}]"
    )

    qweb_deprecated_directives15 = {"t-esc", "t-raw"}
    qweb_deprecated_attrs15 = "|".join(f"@{d}" for d in qweb_deprecated_directives15)
    xpath_qweb_deprecated15 = etree.XPath(
        f"/odoo//template//*[{qweb_deprecated_attrs15}] | " f"/openerp//template//*[{qweb_deprecated_attrs15}]"
    )

    @staticmethod
    def _get_boolean_field_by_model(model_name):
        return utils.DFLT_BOOLEAN_FIELDS + (utils.DFLT_BOOLEAN_FIELDS_BY_MODEL.get(model_name) or [])

    @staticmethod
    def _get_numeric_field_by_model(model_name):
        return utils.DFLT_NUMERIC_FIELDS + (utils.DFLT_NUMERIC_FIELDS_BY_MODEL.get(model_name) or [])

    def _get_first_tag(self, fileobj_xml):
        buffer = []
        buffer_lineno = 0
        for lineno, line in enumerate(fileobj_xml):
            line_stripped = line.strip(b" \n")
            if not buffer and line_stripped.startswith(b"<"):
                buffer.append(line_stripped)
                buffer_lineno = lineno + 1
            if buffer and line_stripped.endswith(b">"):
                if line_stripped not in buffer:
                    buffer.append(line_stripped)
                return b" ".join(buffer), buffer_lineno
        return b"", 0

    def update_node(self, manifest_data):
        """Update the etree node of the manifest_data.
        Useful when the file is modified by autofix and a new line is inserted/removed.
        It will update the sourceline of the nodes"""
        with open(manifest_data["filename"], "rb") as f_xml:
            node = etree.parse(f_xml)
            manifest_data.update({"node": node})
            f_xml.seek(0)
            first_tag, first_tag_lineno = self._get_first_tag(f_xml)
            manifest_data.update(
                {
                    "node": node,
                    "first_tag": first_tag,
                    "first_tag_lineno": first_tag_lineno,
                }
            )
            manifest_data.pop("_tag_locator", None)
            return node

    def _get_tag_locator(self, manifest_data):
        locator = manifest_data.get("_tag_locator")
        if locator is None:
            locator = node_xml.XMLStartTagLocator(manifest_data["filename"], manifest_data["node"])
            manifest_data["_tag_locator"] = locator
        return locator

    def __init__(
        self,
        manifest_datas,
        module_name,
        enable,
        disable,
        module_version,
        autofix,
        xml_attributes_order=None,
    ):
        super().__init__(enable, disable, module_name, module_version, autofix)
        self.manifest_datas = manifest_datas or []
        if xml_attributes_order is None:
            self.xml_attributes_order = [
                ("t-if", "t-else", "t-elif"),
                ("id", "t-att-id", "t-attf-id"),
                ("class", "t-att-class", "t-attf-class"),
            ]
        else:
            self.xml_attributes_order = xml_attributes_order
        self.autofix = autofix
        for manifest_data in self.manifest_datas:
            try:
                node = self.update_node(manifest_data)
                manifest_data.update(
                    {
                        "file_error": None,
                        "disabled_checks": self._get_disabled_checks(node, manifest_data),
                    }
                )
            except (
                FileNotFoundError,
                etree.XMLSyntaxError,
                UnicodeDecodeError,
            ) as xml_err:
                manifest_data.update(
                    {
                        "node": etree.Element("__empty__"),
                        "file_error": str(xml_err).replace(manifest_data["filename"], ""),
                        "disabled_checks": set(),
                    }
                )

    def _get_disabled_checks(self, node, manifest_data):
        """Get the check-name disable comments from etree XML node

        e.g. <!-- oca-hooks:disable=check-name -->
        """
        all_checks_disabled = set()
        for comment_node in self.xpath_comment(node):
            checks_disabled, use_deprecated = utils.checks_disabled(comment_node.text)
            all_checks_disabled |= set(checks_disabled)
            if use_deprecated:
                print(
                    f"{manifest_data['filename_short']}:{comment_node.sourceline} WARNING. DEPRECATED. Use oca-disable instead."
                )
        return all_checks_disabled

    def getattr_checks(self, manifest_data, prefix):
        disable_node = manifest_data["disabled_checks"]
        yield from utils.getattr_checks(self, prefix, disable_node)

    @classmethod
    def _get_priority(cls, view):
        try:
            priority_node = cls.xpath_view_priority(view)[0]
            return int(priority_node.get("eval", priority_node.text) or 0)
        except (IndexError, ValueError):
            # IndexError: If the field is not found
            # ValueError: If the value found is not valid integer
            return 0

    @classmethod
    def _is_replaced_field(cls, view):
        try:
            arch = cls.xpath_view_arch_xml(view)[0]
        except IndexError:
            return False
        replaces = cls.xpath_view_replaces(arch)
        return bool(replaces)

    @utils.only_required_for_checks("xml-header-missing", "xml-header-wrong")
    def check_xml_header(self):
        """* Check xml-header-missing
        Generated when the XML file is missing the XML declaration header '<?xml version="1.0" encoding="UTF-8" ?>'

        * Check xml-header-wrong
        Generated when the XML file declaration header is different than expected (case sensitive).
        """
        for manifest_data in self.manifest_datas:
            first_tag = manifest_data.get("first_tag")
            if first_tag is None:
                # Error reading the file, skip checks
                continue
            if not first_tag.startswith(b"<?xml "):
                if self.is_message_enabled("xml-header-missing", manifest_data["disabled_checks"]):
                    self.register_error(
                        code="xml-header-missing",
                        message="XML missing header",
                        filepath=manifest_data["filename_short"],
                        line=1,
                    )
                    if self.autofix:
                        with open(manifest_data["filename"], "rb") as f_xml:
                            content = b'<?xml version="1.0" encoding="UTF-8" ?>\n' + f_xml.read()
                        utils.perform_fix(manifest_data["filename"], content)
                        self.update_node(manifest_data)  # update sourceline after insert a new line
            elif self.is_message_enabled("xml-header-wrong", manifest_data["disabled_checks"]):
                new_content = XML_HEADER_RE.sub(XML_HEADER_EXPECTED, first_tag, count=1)
                if new_content != first_tag:
                    self.register_error(
                        code="xml-header-wrong",
                        message=(
                            f"XML header expected '{XML_HEADER_EXPECTED.decode('UTF-8')}' "
                            f"but received '{first_tag.decode('UTF-8')}'"
                        ),
                        filepath=manifest_data["filename_short"],
                        line=manifest_data["first_tag_lineno"],
                    )
                    if self.autofix:
                        with open(manifest_data["filename"], "rb") as f_xml:
                            content = f_xml.read()
                        utils.perform_fix(
                            manifest_data["filename"],
                            XML_HEADER_RE.sub(XML_HEADER_EXPECTED, content, count=1),
                        )
                        self.update_node(manifest_data)  # update sourceline after remove a possible line

    # Not set only_required_for_checks because of the calls to visit_xml_record... methods
    def check_xml_records(self):
        """* Check xml-record-missing-id
        Generated when a <record> tag has no id.

        * Check xml-duplicate-record-id

        If a module has duplicated record_id AKA xml_ids
        file1.xml
            <record id="xmlid_name1"
        file2.xml
            <record id="xmlid_name1"

        * Check xml-duplicate-fields in all record nodes
            <record id="xmlid_name1"...
                <field name="field_name1"...
                <field name="field_name1"...
        """
        xmlids_section: Dict[str, List[FileElementPair]] = defaultdict(list)
        xml_fields = defaultdict(list)
        for manifest_data in self.manifest_datas:
            for record in self.xpath_record(manifest_data["node"]):
                record_id = record.get("id")

                if not record_id and self.is_message_enabled(
                    "xml-record-missing-id", manifest_data["disabled_checks"]
                ):
                    self.register_error(
                        code="xml-record-missing-id",
                        message="Record has no id, add a unique one to create a new record, use an existing one to update it",
                        filepath=manifest_data["filename_short"],
                        line=record.sourceline,
                    )

                if self.is_message_enabled("xml-duplicate-record-id", manifest_data["disabled_checks"]):
                    # xmlids_duplicated
                    xmlid_key = (
                        f"{manifest_data['data_section']}/{record_id}"
                        f"_noupdate_{record.getparent().get('noupdate', '0')}"
                    )
                    xmlids_section[xmlid_key].append(FileElementPair(manifest_data["filename_short"], record))

                # fields_duplicated
                if self.is_message_enabled("xml-duplicate-fields", manifest_data["disabled_checks"]):
                    for field in self.xpath_record_fields_wname(record):
                        xml_fields[(field.get("name"), field.getparent())].append((manifest_data, field))

                # call "visit_xml_record_*" methods to re-use the same node xpath loop
                for meth in self.getattr_checks(manifest_data, "visit_xml_record"):
                    meth(manifest_data, record)

        # xmlids_duplicated (empty dict if check is not enabled)
        for __, records in xmlids_section.items():
            if len(records) < 2:
                continue
            self.register_error(
                code="xml-duplicate-record-id",
                message=f"Duplicate xml record id `{records[0].element.get('id')}`",
                filepath=records[0].filename,
                line=records[0].element.sourceline,
                extra_positions=[(record.filename, record.element.sourceline) for record in records[1:]],
            )

        # fields_duplicated (empty dict if check is not enabled)
        for field_key, fields in xml_fields.items():
            if len(fields) < 2:
                continue
            self.register_error(
                code="xml-duplicate-fields",
                message=f"Duplicate xml field `{field_key[0]}`",
                filepath=fields[0][0]["filename_short"],
                line=fields[0][1].sourceline,
                extra_positions=[(field[0]["filename_short"], field[1].sourceline) for field in fields[1:]],
            )

    @utils.only_required_for_checks("xml-syntax-error")
    def check_xml_syntax_error(self):
        """* Check xml-syntax-error
        Check syntax of XML files declared in the Odoo manifest"""
        for manifest_data in self.manifest_datas:
            if not manifest_data["file_error"]:
                continue
            self.register_error(
                code="xml-syntax-error",
                message=manifest_data["file_error"],
                filepath=manifest_data["filename_short"],
                line=1,
            )

    def _get_expected_tag_position_order(self, record):
        expected_order = []
        if not self.xml_attributes_order:
            return expected_order
        for group in self.xml_attributes_order:
            present = [attr for attr in group if attr in record.attrib]
            expected_order.extend(present)
        # Only enforce if there are multiple configured attributes, or if it is a special tag
        is_special_tag = record.tag in ("record", "menuitem", "template")
        if len(expected_order) > 1 or (len(expected_order) == 1 and is_special_tag):
            return expected_order
        # if only one attribute is present and it is a non-special tag, do not enforce its absolute position as first
        return []

    def _report_tag_position_error(self, record, expected_order, manifest_data):
        keys = list(record.attrib.keys())
        if keys[: len(expected_order)] == expected_order:
            return

        expected_str = " ".join(f'{attr}="{record.attrib[attr]}"' for attr in expected_order)
        message = f"The expected attributes order is `<{record.tag} {expected_str} ...>`"
        info = f"Use `<{record.tag} {expected_str} ...>` instead"

        self.register_error(
            code="xml-tag-position",
            message=message,
            info=info,
            filepath=manifest_data["filename_short"],
            line=record.sourceline,
        )
        if self.autofix:
            self.autofix_tag_position(record, expected_order, manifest_data)

    @utils.only_required_for_checks("xml-tag-position")
    def check_xml_tag_position(self):
        """* Check xml-tag-position
        Check the position of XML attributes.
        The order is dynamically configurable via xml_attributes_order.
        """
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-tag-position", manifest_data["disabled_checks"]):
                continue
            for record in manifest_data["node"].iter():
                if not isinstance(record.tag, str) or not record.attrib:
                    continue

                expected_order = self._get_expected_tag_position_order(record)
                if expected_order:
                    self._report_tag_position_error(record, expected_order, manifest_data)

    def _check_xml_field_eval(self, manifest_data, record):
        if not (
            self.is_message_enabled("xml-field-bool-without-eval", manifest_data["disabled_checks"])
            or self.is_message_enabled("xml-field-numeric-without-eval", manifest_data["disabled_checks"])
        ):
            # skip if none of the checks are enabled
            return
        for field in record.xpath(".//field[@name and not(@eval) and text() and not(@type)]"):
            field_name = field.get("name")
            field_text = field.text.title()
            model_name = None
            if (record := field.getparent()) is not None:
                model_name = record.get("model")
            if not model_name:
                continue
            needs_fix = False
            if (
                self.is_message_enabled("xml-field-bool-without-eval", manifest_data["disabled_checks"])
                and field_text in ["True", "False"]
                and field_name in self._get_boolean_field_by_model(model_name)
            ):
                self.register_error(
                    code="xml-field-bool-without-eval",
                    message=f"Field `{field_name}` with boolean value without `eval` attribute",
                    filepath=manifest_data["filename_short"],
                    line=field.sourceline,
                )
                needs_fix = True
            elif (
                self.is_message_enabled("xml-field-numeric-without-eval", manifest_data["disabled_checks"])
                and NUMBER_RE.match(field_text)
                and field_name in self._get_numeric_field_by_model(model_name)
            ):
                self.register_error(
                    code="xml-field-numeric-without-eval",
                    message=f"Field `{field_name}` with numeric value without `eval` attribute",
                    filepath=manifest_data["filename_short"],
                    line=field.sourceline,
                )
                needs_fix = True
            if needs_fix and self.autofix:
                field_copy = deepcopy(field)
                field.attrib["eval"] = field_text
                field.text = None
                node_content = node_xml.NodeContent(manifest_data["filename"], field)

                field_regex = (
                    rf"<{re.escape(field.tag)}\s+name\s*=\s*(?P<q>[\"']){re.escape(field_name)}(?P=q).*".encode()
                )
                spaces_match = re.search(field_regex, node_content.content_node)
                if spaces_match:
                    content_node2 = node_content.content_node.replace(
                        spaces_match.group(), etree.tostring(field).rstrip(b" \n")
                    )
                    if content_node2 != node_content.content_node:
                        node_content.content_node = content_node2.replace(b"/>", b" />")
                        utils.perform_fix(manifest_data["filename"], bytes(node_content))
                    else:
                        field = field_copy  # revert changes if not fixed

    @utils.only_required_for_checks(
        "xml-field-bool-without-eval",
        "xml-field-numeric-without-eval",
        "xml-redundant-module-name",
    )
    def visit_xml_record(self, manifest_data, record):
        """* Check xml-redundant-module-name

        If the module is called "module_a" and the xmlid is
        `<record id="module_a.xmlid_name1" ...`

        The "module_a." is redundant it could be replaced to only
        `<record id="xmlid_name1" ...`

        * Check xml-field-bool-without-eval

        if the record is boolean but without eval attribute
        `<field name="active">True</field>`
        instead of
        `<field name="active" eval="True" />`

        * Check xml-field-numeric-without-eval

        if the record is integer but without eval attribute
        `<field name="sequence">100</field>`
        instead of
        `<field name="sequence" eval="100" />`
        """
        self._check_xml_field_eval(manifest_data, record)
        record_id = record.get("id")
        if not record_id:
            return

        xmlid_module, xmlid_name = record_id.split(".") if "." in record_id else ["", record_id]
        if xmlid_module == self.module_name and self.is_message_enabled(
            "xml-redundant-module-name", manifest_data["disabled_checks"]
        ):
            self.register_error(
                code="xml-redundant-module-name",
                message=f'Redundant module name `<{record.tag} id="{record_id}"`',
                info=f'Use `<{record.tag} id="{xmlid_name}"` instead',
                filepath=manifest_data["filename_short"],
                line=record.sourceline,
            )
            if self.autofix:
                locator = self._get_tag_locator(manifest_data)
                content = locator.rewrite_start_tag(
                    locator.content,
                    record,
                    attr_value_replacements={"id": xmlid_name.encode()},
                )
                if content != locator.content:
                    record.attrib["id"] = xmlid_name
                    utils.perform_fix(manifest_data["filename"], content)
                    self.update_node(manifest_data)

    def autofix_tag_position(self, node, expected_attrs, manifest_data):
        attrs = dict(node.attrib)
        locator = self._get_tag_locator(manifest_data)
        content = locator.rewrite_start_tag(locator.content, node, first_attr=expected_attrs)
        if content != locator.content:
            priority_attrs = {k: attrs.pop(k) for k in expected_attrs if k in attrs}
            node.attrib.clear()
            node.attrib.update({**priority_attrs, **attrs})
            utils.perform_fix(manifest_data["filename"], content)
            self.update_node(manifest_data)

    @utils.only_required_for_checks("xml-view-dangerous-replace-low-priority", "xml-deprecated-tree-attribute")
    def visit_xml_record_view(self, manifest_data, record):
        """* Check xml-view-dangerous-replace-low-priority in ir.ui.view

            <field name="priority" eval="10"/>
            ...
                <field name="name" position="replace"/>

        * Check xml-deprecated-tree-attribute
          The tree-view declaration is using a deprecated attribute.
        """
        if record.get("model") != "ir.ui.view":
            return
        # view_dangerous_replace_low_priority
        if self.is_message_enabled("xml-view-dangerous-replace-low-priority", manifest_data["disabled_checks"]):
            priority = self._get_priority(record)
            is_replaced_field = self._is_replaced_field(record)
            # TODO: Add self.config.min_priority instead of DFTL_MIN_PRIORITY
            if is_replaced_field and priority < DFTL_MIN_PRIORITY:
                self.register_error(
                    code="xml-view-dangerous-replace-low-priority",
                    message=f"Dangerous use of `replace` from view with priority {priority} < {DFTL_MIN_PRIORITY}",
                    info='Only replace as a last resort. Try `position="attributes"`, `position="move"` or `invisible="1"` first',
                    filepath=manifest_data["filename_short"],
                    line=record.sourceline,
                )

        # deprecated_tree_attribute
        if self.is_message_enabled("xml-deprecated-tree-attribute", manifest_data["disabled_checks"]):
            for deprecate_attr_node in self.xpath_tree_deprecated(record):
                deprecate_attr_str = ",".join(set(deprecate_attr_node.attrib.keys()) & self.tree_deprecate_attrs)
                self.register_error(
                    code="xml-deprecated-tree-attribute",
                    message=f'Deprecated "<tree {deprecate_attr_str}=..."',
                    filepath=manifest_data["filename_short"],
                    line=deprecate_attr_node.sourceline,
                )

    @utils.only_required_for_checks("xml-create-user-wo-reset-password")
    def visit_xml_record_user(self, manifest_data, record):
        """* Check xml-create-user-wo-reset-password
        records of user without `context="{'no_reset_password': True}"`
        This context avoid send email and mail log warning
        """
        # xml_create_user_wo_reset_password
        if record.get("model") != "res.users":
            return
        if record.xpath("field[@name='name'][1]") and "no_reset_password" not in (record.get("context") or ""):
            # if exists field="name" then is a new record
            # then should be context
            self.register_error(
                code="xml-create-user-wo-reset-password",
                message="record res.users without `context=\"{'no_reset_password': True}\"`",
                filepath=manifest_data["filename_short"],
                line=record.sourceline,
            )

    @utils.only_required_for_checks("xml-not-valid-char-link")
    def check_xml_not_valid_char_link(self):
        """* Check xml-not-valid-char-link
        The resource in in src/href contains a not valid character."""
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-not-valid-char-link", manifest_data["disabled_checks"]):
                continue

            for node in self.xpath_char_links(manifest_data["node"]):
                resource = node.get("href", "") or node.get("src", "")
                ext = os.path.splitext(os.path.basename(resource))[1]
                if resource.startswith("/") and not re.search("^[.][a-zA-Z]+$", ext):
                    self.register_error(
                        code="xml-not-valid-char-link",
                        message="The resource in in src/href contains a not valid character",
                        filepath=manifest_data["filename_short"],
                        line=node.sourceline,
                    )

    def verify_qweb_replace(self, template, manifest_data):
        try:
            priority = int(template.get("priority"))
        except (ValueError, TypeError):
            priority = 0
        for child in template.iterchildren():
            # TODO: Add self.config.min_priority instead of DFTL_MIN_PRIORITY
            if child.get("position") == "replace" and priority < DFTL_MIN_PRIORITY:
                self.register_error(
                    code="xml-dangerous-qweb-replace-low-priority",
                    message=f"Dangerous use of `replace` from view with priority {priority} < {DFTL_MIN_PRIORITY}",
                    info='Only replace as a last resort. Try `position="attributes"`, `position="move"` or `t-if="False"` first',
                    filepath=manifest_data["filename_short"],
                    line=child.sourceline,
                )

    @staticmethod
    def get_template_xmlid(template, manifest_data):
        template_id = template.get("id")
        if not template_id:  # pragma: no cover
            return ""

        return f"{manifest_data['data_section']}/{template_id}_noupdate_{template.getparent().get('noupdate', '0')}"

    @utils.only_required_for_checks(
        "xml-dangerous-qweb-replace-low-priority",
        "xml-duplicate-template-id",
    )
    def check_xml_templates(self):
        """* Check xml-dangerous-qweb-replace-low-priority
        Dangerous qweb view defined with low priority

        * Check xml-duplicate-template-id
        Triggered when two templates share the same ID
        """
        template_ids: Dict[str, List[FileElementPair]] = defaultdict(list)
        for manifest_data in self.manifest_datas:
            for template in self.xpath_template(manifest_data["node"]):
                if self.is_message_enabled(
                    "xml-dangerous-qweb-replace-low-priority",
                    manifest_data["disabled_checks"],
                ):
                    self.verify_qweb_replace(template, manifest_data)
                if self.is_message_enabled("xml-duplicate-template-id", manifest_data["disabled_checks"]):
                    template_id = self.get_template_xmlid(template, manifest_data)
                    if not template_id:  # pragma: no cover
                        continue
                    template_ids[template_id].append(FileElementPair(manifest_data["filename_short"], template))

        for xmlid_key, records in template_ids.items():
            if len(records) < 2:
                continue
            self.register_error(
                code="xml-duplicate-template-id",
                message=f"Duplicate xml template id `{xmlid_key}`",
                filepath=records[0].filename,
                line=records[0].element.sourceline,
                extra_positions=[(record.filename, record.element.sourceline) for record in records[1:]],
            )

    @utils.only_required_for_checks("xml-deprecated-data-node")
    def check_xml_deprecated_data_node(self):
        """* Check xml-deprecated-data-node
        Deprecated <data> node inside <odoo> xml node"""
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-deprecated-data-node", manifest_data["disabled_checks"]):
                continue
            for data_node in self.xpath_deprecated_data(manifest_data["node"]):
                self.register_error(
                    code="xml-deprecated-data-node",
                    message="Deprecated `<data>` node",
                    info='Use `<odoo>` instead of `<odoo><data>` or `<odoo noupdate="1">` instead of `<odoo><data noupdate="1">`',
                    filepath=manifest_data["filename_short"],
                    line=data_node.sourceline,
                )

    @utils.only_required_for_checks("xml-deprecated-openerp-node")
    def check_xml_deprecated_openerp_node(self):
        """* Check xml-deprecated-openerp-node
        deprecated <openerp> xml node"""
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-deprecated-openerp-node", manifest_data["disabled_checks"]):
                continue
            for openerp_node in self.xpath_openerp(manifest_data["node"]):
                self.register_error(
                    code="xml-deprecated-openerp-node",
                    message="Deprecated `<openerp>` xml node",
                    info="Use `<odoo>` instead",
                    filepath=manifest_data["filename_short"],
                    line=openerp_node.sourceline,
                )

    @utils.only_required_for_checks("xml-deprecated-qweb-directive")
    def check_xml_deprecated_qweb_directive(self):
        """* Check xml-deprecated-qweb-directive
        for use of deprecated QWeb directives t-*-options"""
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-deprecated-qweb-directive", manifest_data["disabled_checks"]):
                continue
            for node in self.xpath_qweb_deprecated(manifest_data["node"]):
                directive_str = ", ".join(set(node.attrib) & self.qweb_deprecated_directives)
                self.register_error(
                    code="xml-deprecated-qweb-directive",
                    message=f"Deprecated QWeb directive `{directive_str}`. Use `t-options` instead",
                    filepath=manifest_data["filename_short"],
                    line=node.sourceline,
                )

    @utils.only_required_for_checks("xml-deprecated-qweb-directive-15")
    def check_xml_deprecated_qweb_directives_15(self):
        """* Check xml-deprecated-qweb-directive-15
        t-esc and t-raw directives are deprecated in Odoo v15.0, use t-out instead.
        For more details https://github.com/odoo/odoo/commit/01875541b1a8131cb and https://github.com/odoo/odoo/pull/70004
        """
        if not self.module_version or (self.module_version and self.module_version < Version("15")):
            return
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-deprecated-qweb-directive-15", manifest_data["disabled_checks"]):
                continue
            locator = self._get_tag_locator(manifest_data) if self.autofix else None
            replacements = []
            for node in self.xpath_qweb_deprecated15(manifest_data["node"]):
                node_attrs = set(node.attrib)
                node_attrs_deprecated = node_attrs & self.qweb_deprecated_directives15
                self.register_error(
                    code="xml-deprecated-qweb-directive-15",
                    message=f"Deprecated QWeb directive `{', '.join(node_attrs_deprecated)}`. Use `t-out` instead",
                    filepath=manifest_data["filename_short"],
                    line=node.sourceline,
                )
                if self.autofix and "t-out" not in node_attrs:
                    # If t-out already exists, skip autofix to avoid clobbering another value.
                    attr_deprecated = next(attr for attr in node.attrib if attr in node_attrs_deprecated)
                    attr_span = locator.get_attr(node, attr_deprecated)
                    if not attr_span:
                        continue
                    replacements.append((attr_span.name_start, attr_span.name_end, b"t-out"))
                    value_deprecated = node.attrib.pop(attr_deprecated)
                    node.attrib["t-out"] = value_deprecated
            if replacements:
                content = locator.content
                for start, end, new_name in reversed(replacements):
                    content = content[:start] + new_name + content[end:]
                utils.perform_fix(manifest_data["filename"], content)
                self.update_node(manifest_data)

    @utils.only_required_for_checks("xml-xpath-translatable-item")
    def check_xml_xpath(self):
        """* Check xml-xpath-translatable-item check `xpath` nodes using `contains(text(), 'Text translatable')`
        Since that the text could be translated so it is a mutable value.
        It could raise `ValueError` exception if the language is changed.
        """
        for manifest_data in self.manifest_datas:
            for xpath_node in self.xpath_xpath(manifest_data["node"]):
                node_expr = (xpath_node.get("expr") or "").replace(" ", "")
                if "[contains(text()" in node_expr or "[text()=" in node_expr:
                    self.register_error(
                        code="xml-xpath-translatable-item",
                        message="Use of translatable xpath `text()`",
                        filepath=manifest_data["filename_short"],
                        line=xpath_node.sourceline,
                    )

    @utils.only_required_for_checks("xml-oe-structure-missing-id")
    def check_xml_oe_structure(self):
        """* Check xml-oe-structure-missing-id

        Ensure all tags with class 'oe_structure' have an ID. For more information on the rationale, see:
        https://github.com/OCA/odoo-pre-commit-hooks/issues/27
        """
        for manifest_data in self.manifest_datas:
            for xpath_node in self.xpath_oe_structure_woid(manifest_data["node"]):
                self.register_error(
                    code="xml-oe-structure-missing-id",
                    message=(
                        "Consider removing the class `oe_structure` or adding a proper "
                        "id to the tag. The id must contain `oe_structure`"
                    ),
                    filepath=manifest_data["filename_short"],
                    line=xpath_node.sourceline,
                )

    @utils.only_required_for_checks("xml-deprecated-res-groups-category-id")
    def check_xml_deprecated_res_groups_category_id(self):
        """* Check xml-deprecated-res-groups-category-id

        Odoo 19 removed the field `category_id` of `res.groups`. It was replaced by `privilege_id`,
        a many2one to the new model `res.groups.privilege`, so a record still writing `category_id`
        breaks the installation with
        `ValueError: Invalid field 'category_id' on model 'res.groups'`.
        The autofix removes the field, the very change Odoo applied to its own groups whose category
        was only a technical one. Set `privilege_id` by hand instead when the group is meant to be
        displayed under a privilege in the user form.
        For more details https://github.com/odoo/odoo/commit/33637d137ed52f5faabaafd5c208e187042be8eb
        and https://github.com/odoo/odoo/pull/199988
        """
        if not self.module_version or self.module_version < Version("19"):
            return

        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-deprecated-res-groups-category-id", manifest_data["disabled_checks"]):
                continue
            deprecated_fields = []
            for field_node in self.xpath_res_groups_category(manifest_data["node"]):
                self.register_error(
                    code="xml-deprecated-res-groups-category-id",
                    message='Deprecated `<field name="category_id"` of `res.groups` removed in Odoo 19.0',
                    info='Use `<field name="privilege_id" ref="..."` with a `res.groups.privilege` record instead',
                    filepath=manifest_data["filename_short"],
                    line=field_node.sourceline,
                )
                deprecated_fields.append(field_node)
            if not self.autofix or not deprecated_fields:
                continue
            locator = self._get_tag_locator(manifest_data)
            content = locator.remove_elements(deprecated_fields)
            if content != locator.content:
                utils.perform_fix(manifest_data["filename"], content)
                self.update_node(manifest_data)  # update sourceline after removing lines

    @utils.only_required_for_checks("xml-deprecated-oe-chatter")
    def check_xml_deprecated_oe_chatter(self):
        """* Check xml-deprecated-oe-chatter

        Odoo 18 introduced a new XML tag `<chatter/>` which replaces the old way to declare
        chatters on form views. For more information, see:
        https://github.com/odoo/odoo/pull/156463
        """
        if not self.module_version or (self.module_version and self.module_version < Version("18")):
            return

        for manifest_data in self.manifest_datas:
            for xpath_node in self.xpath_oe_chatter(manifest_data["node"]):
                self.register_error(
                    code="xml-deprecated-oe-chatter",
                    message=("Please replace old style chatters with the new tag <chatter/>."),
                    filepath=manifest_data["filename_short"],
                    line=xpath_node.sourceline,
                )

    @staticmethod
    def _img_states_dimension(img_node, dimension):
        """True when the `<img>` states its `dimension` ("width" or "height") by the attribute,
        by one of the dynamic QWeb forms of the attribute, by the same property of an inline
        `style` (with a value other than `auto`) or by an inline `aspect-ratio`."""
        if any(img_node.get(attr) for attr in (dimension, f"t-att-{dimension}", f"t-attf-{dimension}")):
            return True
        if img_node.get("t-att") or img_node.get("t-att-style") or img_node.get("t-attf-style"):
            # the attributes or the style are built at render time and cannot be told statically
            return True
        style = img_node.get("style") or ""
        if "aspect-ratio" in style:
            return True
        return bool(re.search(rf"(?<![\w-]){dimension}\s*:\s*(?!auto\b|inherit\b|initial\b|unset\b)[^;\s]", style))

    def _report_template_ids(self):
        """The ids of the templates that an `ir.actions.report` of the module renders"""
        if not hasattr(self, "_report_template_ids_cache"):
            names = set()
            for manifest_data in self.manifest_datas:
                names.update(name.strip().split(".")[-1] for name in self.xpath_report_names(manifest_data["node"]))
            self._report_template_ids_cache = names
        return self._report_template_ids_cache

    def _img_is_exempt(self, img_node, manifest_data):
        """True when the picture is in a place where stating its size is useless or harmful.
        Every rule is a structural fact of the XML (a name, a path, an attribute), never a guess
        about the picture."""
        classes = (img_node.get("class") or "").split()
        if IMG_FIXED_SIZE_CLASS_RE.search(img_node.get("class") or ""):
            return True  # the class already fixes the size, e.g. `o_image_64_cover`
        if "position-absolute" in classes or IMG_OUT_OF_FLOW_RE.search(img_node.get("style") or ""):
            return True  # out of the flow: it cannot move the content around it
        ancestors = list(img_node.iterancestors())
        if any(ancestor.tag == "noscript" for ancestor in ancestors):
            return True  # tracking pixels, only rendered without javascript
        template = next((ancestor for ancestor in ancestors if ancestor.tag == "template"), None)
        template_id = ((template.get("id") if template is not None else None) or "").split(".")[-1]
        inherit_id = (template.get("inherit_id") if template is not None else None) or ""
        calls = list(template.xpath(".//@t-call")) if template is not None else []
        path = manifest_data["filename_short"].replace(os.sep, "/")  # the rules are written with "/"
        # PDF reports: the engine is not a browser and the page is not scrolled
        if (
            IMG_REPORT_INHERIT_RE.search(inherit_id)
            or IMG_REPORT_ID_RE.search(template_id)
            or IMG_REPORT_PATH_RE.search(path)
            or template_id in self._report_template_ids()
            or any(IMG_REPORT_CALL_RE.match(call) for call in calls)
        ):
            return True
        # Mails
        if (
            IMG_MAIL_REF_RE.match(inherit_id)
            or IMG_MAIL_PATH_RE.search(path)
            or IMG_MAIL_PATH_RE.search(template_id)
            or IMG_MAIL_PATH_RE.search(inherit_id.split(".")[-1])
            or any(IMG_MAIL_REF_RE.match(call) for call in calls)
        ):
            return True
        # Content that the user replaces with the website builder. A picture whose `src` is built
        # by the template (the logo of the website, the photo of a record) is not replaced by the
        # user and its size is known only to the template, so it is still reported
        dynamic_src = any(img_node.get(attr) for attr in ("t-att-src", "t-attf-src", "t-att"))
        if dynamic_src:
            return False
        if IMG_BUILDER_ID_RE.search(template_id) or "snippet" in inherit_id:
            return True
        return (
            any(
                ancestor.get("data-snippet") is not None
                or IMG_BUILDER_CLASSES & set((ancestor.get("class") or "").split())
                for ancestor in ancestors
            )
            or img_node.get("data-snippet") is not None
        )

    @utils.only_required_for_checks("xml-img-without-size")
    def check_xml_img_without_size(self):
        """* Check xml-img-without-size

        The `<img>` tag of a QWeb template has no `width` and `height` attributes.
        The browser reserves no space for the picture until it arrives, so everything below it
        moves when it does (Cumulative Layout Shift, reported by Lighthouse and GTmetrix as
        "Use explicit width and height on image elements").
        Use the intrinsic size of the image in pixels: with `img-fluid` or `height: auto` the
        picture still scales down with its container, but the `width` attribute is the width
        that it uses, so a smaller number than the real one shrinks the picture.
        The dynamic forms `t-att-width`, `t-attf-width`, `t-att` and `t-att-style`, a `width` and
        a `height` in the inline `style` and an inline `aspect-ratio` are accepted too.
        Images of a `t-field` or `t-out` widget, whose tag is built by Odoo, and the QWeb views
        declared in the `arch` of an `ir.ui.view` record are not seen here.

        The picture is not reported where stating its size is useless or harmful:
        * a PDF report or a mail: the template inherits or calls a report or mail layout
          (`web.external_layout*`, `web.html_container`, `mail.*`, `mass_mailing.*`), it is the
          template of an `ir.actions.report` of the module, or its file is in a `report/` directory
          or has `mail`, `mailing` or `digest` in its name, or so does the id of the template
          (or of the one it inherits)
        * content that the user replaces in the website builder: a picture with a fixed `src`
          inside a `data-snippet`, an `oe_structure`/`o_editable` zone, a snippet template (`s_*`)
          or a page template. A picture whose `src` is built by the template (`t-att-src`,
          `t-attf-src`: the logo of the website, the photo of a record) is still reported
        * a size already fixed by the class (`o_image_64_cover`) or by `width` and `height` in the
          inline `style`, a picture out of the flow (`position-absolute`, `position: absolute`)
          and a pixel inside `<noscript>`
        Anything else can be silenced with the usual comment of the file.
        """
        for manifest_data in self.manifest_datas:
            if not self.is_message_enabled("xml-img-without-size", manifest_data["disabled_checks"]):
                continue
            for img_node in self.xpath_template_img(manifest_data["node"]):
                if self._img_is_exempt(img_node, manifest_data):
                    continue
                missing = [
                    dimension
                    for dimension in ("width", "height")
                    if not self._img_states_dimension(img_node, dimension)
                ]
                if not missing:
                    continue
                self.register_error(
                    code="xml-img-without-size",
                    message=f"`<img>` without explicit {' and '.join(missing)}",
                    info="Set `width` and `height` to the intrinsic size of the image in pixels"
                    " (`img-fluid` still scales it down) to avoid layout shifts while the image loads",
                    filepath=manifest_data["filename_short"],
                    line=img_node.sourceline,
                )

    @utils.only_required_for_checks("xml-invisible-in-list-view")
    def visit_xml_record_invisible_list(self, manifest_data, record):
        """* Check xml-invisible-in-list-view

        Using `invisible="1"` or `invisible="True"` on a `<field>` inside a `<list>` or `<tree>`
        view does not hide the column properly.  Since Odoo 17 the correct attribute to hide an
        entire column is `column_invisible="True"`.
        For more details see https://www.odoo.com/documentation/17.0/developer/reference/backend/views.html#lists

        Only the columns, the fields that are direct children of the `<list>` or `<tree>`, are
        checked, so the ones added by an inherited view (`<xpath ... position="inside">`,
        `<attribute name="invisible">`) are not reported. A field of a view declared inside a
        field of the list (`<form>`, `<kanban>`, ...) or of a `<groupby>` is not reported either.

        The autofix replaces `invisible="1"` and `invisible="True"` with `column_invisible="True"`.
        The column is then removed as a whole: its header, its footer total and its export
        are gone too, instead of only emptying the cell of each row.
        It is skipped (the error is still reported) when the field already has `column_invisible`.
        """
        if not self.module_version or self.module_version < Version("17"):
            return
        if record.get("model") != "ir.ui.view":
            return
        fixable_nodes = []
        for field_node in self.xpath_invisible_in_list(record):
            field_name = field_node.get("name", "")
            self.register_error(
                code="xml-invisible-in-list-view",
                message=(
                    f'Use `column_invisible="True"` instead of `invisible` '
                    f"for field `{field_name}` inside a list/tree view"
                ),
                info="`invisible` in a list hides the cell per-row; `column_invisible` hides the whole column",
                filepath=manifest_data["filename_short"],
                line=field_node.sourceline,
            )
            if "column_invisible" not in field_node.attrib:
                fixable_nodes.append(field_node)
        if not self.autofix or not fixable_nodes:
            return
        locator = self._get_tag_locator(manifest_data)
        content = locator.content
        replacements = []
        for field_node in fixable_nodes:
            tag_info = locator.get_tag(field_node)
            name_span = tag_info.get_attr("name") if tag_info else None
            attr_span = tag_info.get_attr("invisible") if tag_info else None
            # Do not rewrite another tag if the locator is out of sync with the parsed tree
            if (
                attr_span
                and tag_info.tag == "field"
                and name_span
                and content[name_span.value_start : name_span.value_end] == field_node.get("name", "").encode()
                and content[attr_span.value_start : attr_span.value_end] in {b"1", b"True"}
            ):
                replacements.append(attr_span)
        # Replace from the end to keep the offsets of the previous spans valid
        for attr_span in sorted(replacements, key=lambda span: span.name_start, reverse=True):
            content = (
                content[: attr_span.name_start]
                + b"column_invisible"
                + content[attr_span.name_end : attr_span.value_start]
                + b"True"
                + content[attr_span.value_end :]
            )
        if content != locator.content:
            utils.perform_fix(manifest_data["filename"], content)
            self.update_node(manifest_data)
