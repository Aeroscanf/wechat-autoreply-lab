# Third-Party Notices

WeChat AutoReply Lab is licensed under the MIT License. That license does not
replace the licenses of the third-party components distributed with, imported
by, or used to build the portable executable.

| Component | Version range | Purpose | License / status | Source |
| --- | --- | --- | --- | --- |
| PySide6-Essentials / Qt for Python | `>=6.8,<7.0` | Desktop GUI and bundled Qt libraries | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only; commercial terms are also available from Qt | <https://pypi.org/project/PySide6-Essentials/> |
| shiboken6 | matched to PySide6 | Python/Qt binding runtime | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | <https://pypi.org/project/shiboken6/> |
| wxauto4 | `>=41.1.2,<42` | Visible Windows WeChat UI automation | **No license is declared in the installed package metadata. Redistribution must be reviewed manually; it is not covered by this project's MIT license.** | <https://pypi.org/project/wxauto4/> |
| comtypes | Windows adapter runtime | COM and UI Automation support | MIT | <https://github.com/enthought/comtypes> |
| pywin32 | Windows adapter runtime | Windows APIs and version inspection | PSF | <https://github.com/mhammond/pywin32> |
| keyring | `>=25.0,<26.0` | Windows Credential Manager access | MIT | <https://github.com/jaraco/keyring> |
| PyInstaller | `>=6.11,<7.0` | Build-time packaging and bootloader | GPL-2.0-or-later with its application-distribution exception | <https://pyinstaller.org/en/stable/license.html> |

The project does not copy code from the unlicensed `wxauto-restful-api`
repository and does not bundle `pywechat`, `wxautox4`, or CowAgent.

Before publishing an executable, retain license files collected by the
packager, review Qt LGPL relinking requirements, and resolve the undeclared
`wxauto4` redistribution status. This inventory is not legal advice.
