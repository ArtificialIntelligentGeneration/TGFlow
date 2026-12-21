from pathlib import Path

from tdlib_client import FloodWait, ParseMode, RPCError


def send_recipient(client, recipient, message, media_files, schedule_date, disable_preview, flood_wait_limit=0, wait=None):
    accepted_parts = 0

    def send(action, *args, **kwargs):
        nonlocal accepted_parts
        try:
            result = action(*args, **kwargs)
        except FloodWait as error:
            error.partial_delivery = accepted_parts > 0
            if wait is None or error.value > flood_wait_limit:
                raise
            wait(error.value + 1)
            if client.cancelled():
                raise
            try:
                result = action(*args, **kwargs)
            except FloodWait as retry_error:
                retry_error.partial_delivery = accepted_parts > 0
                raise
        accepted_parts += 1
        return result

    for path in media_files:
        if not Path(path).is_file():
            raise RPCError('Media file is unavailable')
    plain_text = client.formatted(message, ParseMode.HTML)['text']
    if not media_files and not plain_text.strip():
        raise RPCError('Message is empty')
    separate_text = len(plain_text) > 1024
    for index, path in enumerate(media_files):
        if client.cancelled():
            raise TimeoutError('Operation cancelled')
        suffix = Path(path).suffix.lower()
        kind = 'Document'
        if suffix in ('.jpg', '.jpeg', '.png', '.webp'):
            kind = 'Photo'
        elif suffix in ('.mp4', '.mov', '.mkv'):
            kind = 'Video'
        elif suffix in ('.mp3', '.m4a'):
            kind = 'Audio'
        caption = message if index == 0 and not separate_text else None
        send(client.send_media, recipient, path, kind, caption=caption, schedule_date=schedule_date)
    if message.strip() and (not media_files or separate_text):
        if client.cancelled():
            raise TimeoutError('Operation cancelled')
        send(client.send_message, recipient, message, disable_web_page_preview=disable_preview, schedule_date=schedule_date)
