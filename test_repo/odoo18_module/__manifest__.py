{
    'name': 'Odoo 18 Module For Tests',
    'license': 'AGPL-3',
    'author': 'Odoo Community Association (OCA)',
    'version': '18.0.1.0.0',
    'depends': [
        'base',
    ],
    'data': [
        'views/deprecated_chatter.xml',
        'views/deprecated_qweb_directives15.xml',
        'views/img_without_size.xml',
        'views/img_without_size_disabled.xml',
        'views/mail_images.xml',
        'views/invisible_in_list.xml',
        'views/res_groups_category.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'odoo18_module/static/src/scss/fonts.scss',
            'odoo18_module/static/src/scss/imports.scss',
        ],
        'web.report_assets_pdf': [
            'odoo18_module/static/src/scss/report_fonts.scss',
        ],
    },
}
