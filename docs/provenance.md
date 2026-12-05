# Provenance and dependency licenses

Original implementation, fixtures and assets are provided under [MIT](../LICENSE). The following conceptual references contributed zero source files, fixtures or assets to this repository.

| Reference | Independently implemented pattern |
| --- | --- |
| [FactorySemantics ERPNext adapter](https://github.com/factorysemantics/factorysemantics-mes/blob/e0aeefff18655c2b832d571dc223bf80ed252943/src/fsmes/integrations/erp/erpnext_adapter.py) and [outbox](https://github.com/factorysemantics/factorysemantics-mes/blob/e0aeefff18655c2b832d571dc223bf80ed252943/src/fsmes/services/outbox.py), Apache-2.0 with [NOTICE](https://github.com/factorysemantics/factorysemantics-mes/blob/e0aeefff18655c2b832d571dc223bf80ed252943/NOTICE) | Map source IDs in a narrow adapter and persist facts with durable replay evidence. |
| [OpenMES settlement presenter](https://github.com/Mes-Open/OpenMes/blob/b3d490d56c165c855efac953e5a279ceee19a5a3/backend/app/Services/Erp/WorkOrderSettlementPresenter.php) and [snapshot service](https://github.com/Mes-Open/OpenMes/blob/b3d490d56c165c855efac953e5a279ceee19a5a3/backend/app/Services/WorkOrder/WorkOrderSnapshotService.php), [AGPL-3.0 core](https://github.com/Mes-Open/OpenMes/blob/b3d490d56c165c855efac953e5a279ceee19a5a3/LICENSING.md) | Keep consumption, scrap and output distinct and retain historical snapshots. |
| ERPNext [Work Order](https://github.com/frappe/erpnext/blob/8875fcd9a35c45f82c7c9dfa508ba46822094501/erpnext/manufacturing/doctype/work_order/work_order.json), [Stock Entry](https://github.com/frappe/erpnext/blob/8875fcd9a35c45f82c7c9dfa508ba46822094501/erpnext/manufacturing/doctype/stock_entry/stock_entry.json) and [Quality Inspection](https://github.com/frappe/erpnext/blob/8875fcd9a35c45f82c7c9dfa508ba46822094501/erpnext/stock/doctype/quality_inspection/quality_inspection.py), [GPL v3](https://github.com/frappe/erpnext/blob/8875fcd9a35c45f82c7c9dfa508ba46822094501/license.txt), and [Frappe’s history](https://frappe.io/story) | Trace plan, production measurements and review decisions through linked records. |
| [ISA-95](https://www.isa.org/standards-and-publications/isa-standards/isa-standards-committees/isa95), [SmartMOM](https://github.com/HoneyMeta/SmartMOM), [UMH architecture](https://umh.docs.umh.app/docs/architecture/) and [Jeremy Theocharis’s design account](https://www.umh.app/insight/tools-techniques-for-scalable-data-processing-in-industrial-iot) | Separate the enterprise plan from operational evidence and surface review as an operational decision. |

The runtime uses the Python standard library (PSF-2.0) and its bundled SQLite interface. SQLite is public domain. The [runtime lock](../requirements.lock) lists the third-party packages installed from their upstream distributions with their license files. The repository ships no vendored packages, browser binaries, external fonts or assets.

| Runtime packages | License |
| --- | --- |
| Flask, Click, itsdangerous, Jinja2, MarkupSafe, Werkzeug | BSD-3-Clause |
| attrs, blinker, jsonschema, jsonschema-specifications, referencing, rpds-py | MIT |
| typing_extensions | PSF-2.0 |

The [development lock](../requirements-dev.lock) adds Playwright (Apache-2.0), greenlet (MIT and PSF-2.0), iniconfig (MIT), packaging (Apache-2.0 or BSD-2-Clause), pluggy (MIT), Pygments (BSD-2-Clause), and pytest (MIT). Chromium and its notices come with the installed browser distribution.
