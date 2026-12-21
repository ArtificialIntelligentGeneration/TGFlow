# -*- mode: python ; coding: utf-8 -*-

import sys
import os
import sysconfig
from packaging.version import Version
from pathlib import Path

# Используем текущий каталог сборки как патч

# Определяем иконку для сборки
def find_icon():
    """Находит подходящую иконку для текущей платформы."""
    icon_candidates = [
        'icon.icns',  # ICNS файл (предпочтительно для macOS)
        '28538791-c5e2-4ec8-9091-498b7e3e2ebd-_1_.ico',  # основная ICO
        'resources/icon.icns',  # ICNS для macOS (предпочтительно)
        'resources/icon.ico',   # ICO в resources
        'resources/icon.png',   # PNG как fallback
    ]

    for icon_path in icon_candidates:
        if os.path.exists(icon_path):
            return icon_path

    return None

app_icon = find_icon()
if app_icon:
    print(f"Используемая иконка: {app_icon}")
else:
    print("Иконка не найдена, приложение будет без иконки")

hiddenimports = ['tdjson.tdjson_ext', 'keyring.backends.macOS', 'keyring.backends.Windows', 'keyring.backends.SecretService']

a = Analysis(
    ['main.py'],
    pathex=[str(Path.cwd())],
    binaries=[],
    datas=[('resources/icon.icns', 'resources')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TGFlow',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed
    icon=app_icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='TGFlow',
)

# Final macOS bundle – creates a proper .app with Contents/Info.plist
if sys.platform == 'darwin':
    python_target = sysconfig.get_config_var('MACOSX_DEPLOYMENT_TARGET') or '14.4'
    minimum = max(Version('14.4'), Version(str(python_target)))
    app = BUNDLE(
        coll,
        name='TGFlow.app',
        icon=app_icon,
        bundle_identifier='com.aig.tgflow',
        info_plist={'LSMinimumSystemVersion': f'{minimum.major}.{minimum.minor}.{minimum.micro}'},
    )
