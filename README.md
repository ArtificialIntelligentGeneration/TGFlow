# TGFlow

TGFlow is a PyQt6 desktop application for operator-controlled Telegram workflows with local TDLib sessions, message templates, chat selection, scheduled delivery and dry-run support in the main broadcast tab.

## Quick start

Use CPython 3.11 or newer on a platform supported by the pinned `tdjson` wheel. A source installation on Apple Silicon requires macOS 14.4 or later because of the pinned Qt frameworks, plus a compatible CPython build. The local macOS bundle built with Homebrew CPython 3.13 contains interpreter extensions declaring macOS 26.0 as their minimum; its minimum is therefore macOS 26.0. Windows x64 and Linux x64/ARM64 wheels are available but have not been tested with this application.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

On Windows activate `venv\Scripts\activate` before installation.

Under Accounts, enter your Telegram API ID and API hash from [my.telegram.org](https://my.telegram.org). Choose phone authentication or QR. For QR, use Telegram on your phone and open Settings → Devices → Link Desktop Device. Enter your two-step verification password if Telegram requires it.

Existing TGFlow accounts require a fresh authorization. Select the account and choose **Повторно подключить выбранный аккаунт**. Previous session files are retained. Keep your operating system's credential store available. New authorization cannot be restored if its database encryption key is lost.

## Local data

The default application data directory is `~/Library/Application Support/TGFlow` on macOS, the application directory returned by `appdirs` on other platforms. `TGFLOW_DATA_DIR` can select an isolated directory for tests. Keep this directory private. A new session requires access to the operating system credential store.

Use History → **Продолжить очередь** to continue a saved queue. Review uncertain deliveries in Telegram before creating another queue for those recipients. An account with a Telegram restriction requires manual resolution of that restriction. Historic queue files from the old application remain available locally.

## Tests and build

```bash
TGFLOW_DATA_DIR="$(mktemp -d)" python -m unittest discover -s tests -p 'test_*.py' -v
pip install pyinstaller==6.22.3
pyinstaller tgflow_dist.spec
```

Tests use synthetic data and exercise TDLib locally before account authorization. The distribution contains no user sessions. macOS builds produce `dist/TGFlow.app`; Windows/Linux use the corresponding native PyInstaller host. No Windows or Linux build has been validated here.

## Responsible use

Use TGFlow only for authorized communication and respect Telegram's restrictions and recipient preferences. Sending stops for accounts reporting PEER_FLOOD. FLOOD_WAIT pauses eligibility until Telegram's required waiting time has elapsed. No automatic retry of an uncertain delivery is performed.
