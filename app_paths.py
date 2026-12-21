from pathlib import Path
import os
import sys
import tempfile
import json
import appdirs

APP_NAME = 'TGFlow'
APP_AUTHOR = 'AiG'


def _resolve_user_data_dir():
    override = os.environ.get('TGFLOW_DATA_DIR')
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / APP_NAME
    return Path(appdirs.user_data_dir(APP_NAME, APP_AUTHOR))


USER_DATA_DIR = _resolve_user_data_dir()
USER_DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)


def user_file(*parts):
    return USER_DATA_DIR.joinpath(*parts)


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
