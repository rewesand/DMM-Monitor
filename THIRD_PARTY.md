# Third-party notices for DMM Monitor on Windows

Keep the `licenses` folder with the Windows application. It contains the license texts, credits and a `versions.txt` inventory for the build.

## Qt and Qt for Python

DMM Monitor uses Qt Core, Gui, Widgets and Network with PySide6 Essentials and Shiboken6. The bundle includes the Windows and offscreen platform plugins, the modern Windows style and the ICO image plugin. These Qt components are distributed under the GNU Lesser General Public License version 3. The accompanying texts are `LGPL-3.0.txt` and `GPL-3.0.txt` from the Qt Base source archive.

The shared libraries are separate files under `_internal/PySide6` and `_internal/shiboken6`. To use a modified build, replace the libraries and corresponding plugins with compatible versions for the same Windows architecture, Python ABI and Qt interfaces.

| Upstream source archive | SHA-256 |
| --- | --- |
| [Qt Base 6.11.2](https://download.qt.io/archive/qt/6.11/6.11.2/submodules/qtbase-everywhere-src-6.11.2.tar.xz) | `5b2e00eccaf5a4d8c14134ffa0ea8dfd0a35ae1ffc7f8d87fa4305a1ed23cf22` |
| [PySide6 and Shiboken6 6.11.2](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.2-src/pyside-setup-everywhere-src-6.11.2.tar.xz) | `cba47efbaad1bedd529725cbc14e21f156c7a19366f07b3edfbb076ffd7afdf8` |

`Qt-6.11.2-attributions.txt` collects component credits and license texts from the Qt Base archive. See also Qt's [third-party code index](https://doc.qt.io/qt-6.11/licenses-used-in-qt.html) and [licensing information](https://doc.qt.io/qt-6.11/licensing.html).

## Python and supporting libraries

| Component | Included notices |
| --- | --- |
| [CPython](https://www.python.org/downloads/windows/) | `CPython.txt` includes the Python license, Windows distribution notices and third-party terms. |
| [pySerial 3.5](https://github.com/pyserial/pyserial/blob/v3.5/LICENSE.txt) | `pyserial-3.5.txt` contains the BSD 3-Clause license. |
| [PyVISA](https://pypi.org/project/PyVISA/) | `PyVISA.txt` and `PyVISA-AUTHORS.txt` include the MIT license and credits. VISA drivers are supplied separately. |
| [typing_extensions](https://pypi.org/project/typing-extensions/) | `typing_extensions.txt` contains the Python Software Foundation license. |
| [PyInstaller](https://pyinstaller.org/en/stable/license.html) | `PyInstaller.txt` includes the bootloader exception. |

The Windows runtime also includes [OpenSSL](https://openssl-library.org/), libffi and Microsoft Visual C++ runtime libraries. See `CPython.txt` for the Apache 2.0 license, libffi notice and Windows distribution terms.
