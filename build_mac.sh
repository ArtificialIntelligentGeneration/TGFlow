#!/usr/bin/env bash
set -e

APP_NAME="TGFlow"
DMG_NAME="TGFlow"
SPEC_FILE="tgflow_dist.spec"

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
PY_VERSION="${PYTHON:-}"
if [ -z "$PY_VERSION" ]; then
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
      PY_VERSION="$candidate"
      break
    fi
  done
fi
if [ -z "$PY_VERSION" ] || ! "$PY_VERSION" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo 'Set PYTHON to a Python 3.11+ interpreter.'
  exit 1
fi
if ! "$PY_VERSION" -c 'import platform, sys; sys.exit(sys.platform == "darwin" and tuple(map(int, platform.mac_ver()[0].split(".")[:2])) < (14, 4))'; then
  echo 'The pinned Qt runtime requires macOS 14.4 or newer.'
  exit 1
fi
VENV_DIR="venv_build"

# 1. Создаём виртуальное окружение
"$PY_VERSION" -m venv "$VENV_DIR"
source "$VENV_DIR/bin/activate"

# 2. Ставим зависимости
pip install --upgrade pip
pip install -r requirements.txt pyinstaller==6.22.3

# 3. Подготавливаем иконку для сборки
mkdir -p resources

# Проверяем наличие ICNS файла в корне проекта
if [ -f "icon.icns" ]; then
  echo "Использую ICNS иконку из корня проекта: icon.icns"
  cp "icon.icns" "resources/icon.icns"
elif [ -f "28538791-c5e2-4ec8-9091-498b7e3e2ebd-_1_.ico" ]; then
  echo "Использую основную иконку: 28538791-c5e2-4ec8-9091-498b7e3e2ebd-_1_.ico"
  # Копируем ICO файл в resources для использования в spec-файлах
  cp "28538791-c5e2-4ec8-9091-498b7e3e2ebd-_1_.ico" "resources/icon.ico"

  # Пытаемся создать ICNS версию для лучшей совместимости с macOS
  if [ ! -f "resources/icon.icns" ]; then
    echo "Создаю ICNS версию иконки для macOS..."
    # Если есть PNG файл, используем его для конвертации
    if [ -f "resources/icon.png" ]; then
      TMP_ICNS="/tmp/icon_$$.icns"
      if sips -s format icns "resources/icon.png" --out "$TMP_ICNS" >/dev/null 2>&1; then
        mv "$TMP_ICNS" "resources/icon.icns"
        echo "✓ ICNS версия создана из PNG"
      else
        echo "⚠️ Не удалось создать ICNS из PNG, будет использоваться ICO"
      fi
    else
      echo "⚠️ PNG файл не найден, ICNS не создан"
    fi
  fi
else
  echo "⚠️ Ни ICNS, ни основная ICO иконка не найдены"
fi

# 4. Собираем .app (без --onefile)
pyinstaller -y "$SPEC_FILE"

# 5. Проверяем, что bundle имеет расширение .app
if [ ! -d "dist/$APP_NAME.app" ] && [ -d "dist/$APP_NAME" ]; then
  mv "dist/$APP_NAME" "dist/$APP_NAME.app"
fi

# 6. Подготавливаем папку для DMG с ярлыком Applications
rm -rf dmg_src
mkdir dmg_src
cp -R "dist/$APP_NAME.app" dmg_src/
ln -s /Applications dmg_src/Applications

# 7. Упаковка в dmg
DATE_TAG=$(date +%Y-%m-%d)
DMG_FILE="${DMG_NAME}_${DATE_TAG}.dmg"
hdiutil create -volname "$APP_NAME" \
  -srcfolder "dmg_src" \
  -ov -format UDZO "$DMG_FILE"

# 8. Очистка
rm -rf dmg_src

echo "Готово: $DMG_FILE" 