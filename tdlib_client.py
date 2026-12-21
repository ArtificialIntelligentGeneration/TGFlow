import base64
import hashlib
import json
import secrets
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

from filelock import FileLock
from app_paths import user_file, atomic_json


class RPCError(Exception):
    pass


class AuthorizationRequired(RPCError):
    pass


class UncertainDelivery(RPCError):
    pass


class FloodWait(RPCError):
    def __init__(self, seconds):
        self.value = seconds
        super().__init__(f'Telegram requires a wait of {seconds}s')


class PeerFlood(RPCError):
    pass


class ChatType(Enum):
    PRIVATE = 'private'
    BOT = 'bot'
    GROUP = 'group'
    SUPERGROUP = 'supergroup'
    CHANNEL = 'channel'


class ChatMemberStatus(Enum):
    OWNER = 'creator'
    ADMINISTRATOR = 'administrator'
    MEMBER = 'member'
    RESTRICTED = 'restricted'
    LEFT = 'left'
    BANNED = 'banned'


class ParseMode(Enum):
    HTML = 'HTML'
    MARKDOWN = 'Markdown'


class ChatMembersFilter(Enum):
    ADMINISTRATORS = 'administrators'


class UserStatus(Enum):
    ONLINE = 'Online'
    RECENTLY = 'Recently'
    LAST_WEEK = 'LastWeek'
    LAST_MONTH = 'LastMonth'
    OFFLINE = 'Offline'


User = SimpleNamespace
enums = SimpleNamespace(ChatType=ChatType, ChatMemberStatus=ChatMemberStatus,
                        ParseMode=ParseMode, ChatMembersFilter=ChatMembersFilter, UserStatus=UserStatus)


def obj(kind, **fields):
    return {'@type': kind, **fields}


def check_response(response):
    if response.get('@type') != 'error':
        return response
    message = response.get('message', '')
    code = response.get('code')
    if 'PEER_FLOOD' in message:
        raise PeerFlood('PEER_FLOOD: sending restricted by Telegram')
    if code == 429 or message.startswith('FLOOD_WAIT'):
        import re
        match = re.search(r'\d+', message)
        raise FloodWait(int(match.group()) if match else 86400)
    raise RPCError(f'TDLib {code}: {message}')


class NativeTransport:
    def __init__(self):
        import tdjson
        self.lib = tdjson
        self.lib.td_execute(json.dumps(obj('setLogVerbosityLevel', new_verbosity_level=0)).encode())
        self.lock = threading.Lock()
        self.clients = {}

    def create(self, client):
        with self.lock:
            client_id = self.lib.td_create_client_id()
            self.clients[client_id] = client
            return client_id

    def send(self, client_id, request):
        self.lib.td_send(client_id, json.dumps(request).encode())

    def execute(self, request):
        return check_response(json.loads(self.lib.td_execute(json.dumps(request).encode())))

    def pump(self, timeout):
        with self.lock:
            data = self.lib.td_receive(timeout)
            if data:
                update = json.loads(data)
                client = self.clients.get(update.get('@client_id'))
                if client:
                    if update.get('@type') == 'updateAuthorizationState' and update['authorization_state'].get('@type') == 'authorizationStateClosed':
                        self.clients.pop(update['@client_id'], None)
                        if client._file_lock:
                            client._file_lock.release()
                            client._file_lock = None
                    client.receive(update)


_transport = None
_transport_lock = threading.Lock()


def default_transport():
    global _transport
    with _transport_lock:
        if _transport is None:
            _transport = NativeTransport()
        return _transport


def account_directory(session_name):
    identity = hashlib.sha256(str(Path(session_name).resolve()).encode()).hexdigest()
    return user_file('tdlib', identity)


def database_key(directory):
    import keyring
    identity = str(directory)
    key = keyring.get_password('TGFlow TDLib', identity)
    if key is None:
        if (directory / 'db').exists():
            raise AuthorizationRequired('TDLib database key is unavailable')
        key = base64.b64encode(secrets.token_bytes(32)).decode()
        keyring.set_password('TGFlow TDLib', identity, key)
    return key


class Client:
    def __init__(self, session_name, api_id, api_hash, transport=None, key_provider=database_key):
        self.directory = account_directory(session_name)
        self.api_id = int(api_id)
        self.api_hash = api_hash
        self.key_provider = key_provider
        self.transport = transport
        self.client_id = None
        self.state = {}
        self.responses = {}
        self.pending = set()
        self.send_results = {}
        self.folders = []
        self.me = None
        self.expected_account = None
        self._file_lock = None
        self.cancelled = lambda: False

    @property
    def is_connected(self):
        return self.state.get('@type') == 'authorizationStateReady'

    def receive(self, update):
        kind = update.get('@type')
        extra = update.get('@extra')
        if kind == 'error' and isinstance(extra, str):
            self.observe_restriction(update)
        if isinstance(extra, str) and extra in self.pending:
            self.responses[extra] = update
        elif kind == 'updateAuthorizationState':
            self.state = update['authorization_state']
        elif kind in ('updateMessageSendSucceeded', 'updateMessageSendFailed'):
            message = update['message']
            self.send_results[(message['chat_id'], update['old_message_id'])] = update
            if kind == 'updateMessageSendFailed':
                self.observe_restriction(update['error'])
        elif kind == 'updateChatFolders':
            self.folders = update['chat_folders']

    def observe_restriction(self, response):
        try:
            check_response(response)
        except (FloodWait, PeerFlood) as error:
            self.record_send_restriction(error)
        except RPCError:
            pass

    def wait(self, predicate, timeout=30, cancel=True):
        deadline = time.monotonic() + timeout
        while not predicate():
            if cancel and self.cancelled():
                raise TimeoutError('Operation cancelled')
            if time.monotonic() >= deadline:
                raise TimeoutError('TDLib operation timed out')
            self.transport.pump(min(0.1, max(0, deadline - time.monotonic())))

    def request(self, kind, timeout=30, cancel=True, **fields):
        if cancel and self.cancelled():
            raise TimeoutError('Operation cancelled')
        extra = uuid.uuid4().hex
        self.pending.add(extra)
        try:
            self.transport.send(self.client_id, obj(kind, **fields, **{'@extra': extra}))
            self.wait(lambda: extra in self.responses, timeout, cancel)
            return check_response(self.responses.pop(extra))
        finally:
            self.pending.discard(extra)
            self.responses.pop(extra, None)

    def connect(self):
        if self.client_id is not None:
            return
        self.directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.directory.chmod(0o700)
        self._file_lock = FileLock(str(self.directory / 'session.lock'), thread_local=False)
        self._file_lock.acquire(timeout=5)
        try:
            key = self.key_provider(self.directory)
            self.transport = self.transport or default_transport()
            self.client_id = self.transport.create(self)
            self.request('getAuthorizationState')
            self.wait(lambda: bool(self.state))
            if self.state.get('@type') == 'authorizationStateWaitTdlibParameters':
                self.request('setTdlibParameters', database_directory=str(self.directory / 'db'),
                             files_directory=str(self.directory / 'files'), database_encryption_key=key,
                             use_file_database=True, use_chat_info_database=True, use_message_database=True,
                             use_secret_chats=False, api_id=self.api_id, api_hash=self.api_hash,
                             system_language_code='en', device_model='TGFlow Desktop', application_version='1.0',
                             system_version='Desktop')
                self.wait(lambda: self.state.get('@type') != 'authorizationStateWaitTdlibParameters')
        except BaseException:
            Client.stop(self)
            raise

    def start(self):
        self.connect()
        if not self.is_connected:
            Client.stop(self)
            raise AuthorizationRequired('Authorize this account in the Accounts tab')
        try:
            self.me = self.get_me()
            if self.expected_account:
                verify_user_identity(self.me, self.expected_account)
        except BaseException:
            Client.stop(self)
            raise
        return self

    def stop(self):
        if self.client_id is not None:
            if self.state.get('@type') != 'authorizationStateClosed':
                self.transport.send(self.client_id, obj('close'))
                self.wait(lambda: self.state.get('@type') == 'authorizationStateClosed', 30, cancel=False)
            self.client_id = None
        if self._file_lock:
            self._file_lock.release()
            self._file_lock = None

    disconnect = stop

    def get_me(self):
        return self.user(self.request('getMe'))

    def user(self, data):
        status = data.get('status', {})
        status_name = status.get('@type', '').replace('userStatus', '')
        usernames = data.get('usernames') or {}
        names = usernames.get('active_usernames', [])
        return User(id=data['id'], first_name=data.get('first_name', ''), last_name=data.get('last_name', ''),
                    username=names[0] if names else None, phone_number=data.get('phone_number'),
                    is_premium=data.get('is_premium', False), is_bot=data.get('type', {}).get('@type') == 'userTypeBot',
                    is_deleted=data.get('type', {}).get('@type') == 'userTypeDeleted',
                    status=next((s for s in UserStatus if s.value == status_name), None),
                    last_online_date=datetime.fromtimestamp(status['was_online'], timezone.utc) if status.get('was_online') else None)

    def resolve(self, recipient):
        value = str(recipient).strip()
        if value.lstrip('-').isdigit():
            return int(value)
        return self.request('searchPublicChat', username=value.removeprefix('@'))['id']

    def get_chat(self, recipient):
        raw = self.request('getChat', chat_id=self.resolve(recipient))
        kind = raw['type']['@type']
        if kind == 'chatTypePrivate':
            user = self.user(self.request('getUser', user_id=raw['type']['user_id']))
            return SimpleNamespace(id=raw['id'], title=raw['title'], first_name=user.first_name,
                                   username=user.username, type=ChatType.BOT if user.is_bot else ChatType.PRIVATE, raw=raw)
        if kind == 'chatTypeBasicGroup':
            chat_type, username = ChatType.GROUP, None
        elif kind == 'chatTypeSupergroup':
            group = self.request('getSupergroup', supergroup_id=raw['type']['supergroup_id'])
            names = (group.get('usernames') or {}).get('active_usernames', [])
            chat_type = ChatType.CHANNEL if raw['type'].get('is_channel') else ChatType.SUPERGROUP
            username = names[0] if names else None
        else:
            raise RPCError('Unsupported chat type')
        return SimpleNamespace(id=raw['id'], title=raw['title'], first_name=None, username=username, type=chat_type, raw=raw)

    def get_dialogs(self, folder_id=None):
        lists = [obj('chatListMain'), obj('chatListArchive')] if folder_id is None else [obj('chatListFolder', chat_folder_id=folder_id)]
        seen = set()
        for chat_list in lists:
            while True:
                try:
                    self.request('loadChats', chat_list=chat_list, limit=100)
                except RPCError as error:
                    if not str(error).startswith('TDLib 404:'):
                        raise
                    break
            ids = self.request('getChats', chat_list=chat_list, limit=100000)['chat_ids']
            for chat_id in ids:
                if chat_id in seen:
                    continue
                seen.add(chat_id)
                try:
                    chat = self.get_chat(chat_id)
                except (FloodWait, PeerFlood):
                    raise
                except RPCError:
                    continue
                msg = chat.raw.get('last_message') or {}
                date = datetime.fromtimestamp(msg['date'], timezone.utc) if msg.get('date') else None
                yield SimpleNamespace(chat=chat, top_message=SimpleNamespace(date=date))

    def get_chat_member(self, chat_id, user_id):
        member = self.request('getChatMember', chat_id=chat_id, member_id=obj('messageSenderUser', user_id=user_id))
        return self.member(member)

    def member(self, member):
        status = member['status']
        status_name = status['@type'].removeprefix('chatMemberStatus').lower()
        permissions = status.get('permissions') or {}
        sender = member['member_id']
        user = self.user(self.request('getUser', user_id=sender['user_id'])) if sender['@type'] == 'messageSenderUser' else None
        return SimpleNamespace(user=user, status=ChatMemberStatus(status_name),
                               permissions=SimpleNamespace(can_send_messages=permissions.get('can_send_basic_messages', False)))

    def join_chat(self, target):
        if 't.me/+' in target or 'joinchat/' in target:
            result = self.request('joinChatByInviteLink', invite_link=target)
        else:
            chat = Client.get_chat(self, target)
            result = self.request('joinChat', chat_id=chat.id)
        status = result.get('@type')
        if status == 'chatJoinResultSuccess':
            return Client.get_chat(self, result['chat_id'])
        messages = {
            'chatJoinResultRequestSent': 'Chat join request requires approval',
            'chatJoinResultGuardBotApprovalRequired': 'Chat join requires guard bot approval',
            'chatJoinResultDeclined': 'Chat join declined',
        }
        raise RPCError(messages.get(status, 'Unexpected chat join result'))

    def get_chat_members(self, chat_id, filter=None):
        chat = Client.get_chat(self, chat_id)
        if chat.type == ChatType.GROUP:
            members = self.request('getBasicGroupFullInfo', basic_group_id=chat.raw['type']['basic_group_id'])['members']
            for raw in members:
                member = self.member(raw)
                if not filter or member.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR):
                    yield member
            return
        group_id = chat.raw['type']['supergroup_id']
        offset = 0
        while True:
            members = self.request('getSupergroupMembers', supergroup_id=group_id,
                                   filter=obj('supergroupMembersFilterAdministrators') if filter else obj('supergroupMembersFilterRecent'),
                                   offset=offset, limit=200)['members']
            if not members:
                return
            for raw in members:
                yield self.member(raw)
            offset += len(members)

    def get_chat_history(self, chat_id):
        last = 0
        while True:
            messages = self.request('getChatHistory', chat_id=chat_id, from_message_id=last, offset=0, limit=100, only_local=False)['messages']
            messages = [m for m in messages if not last or m['id'] < last]
            if not messages:
                return
            for message in messages:
                sender = message['sender_id']
                user = self.user(self.request('getUser', user_id=sender['user_id'])) if sender['@type'] == 'messageSenderUser' else None
                yield SimpleNamespace(from_user=user, date=datetime.fromtimestamp(message['date'], timezone.utc))
            last = messages[-1]['id']

    def formatted(self, text, parse_mode):
        if not text:
            return obj('formattedText', text='', entities=[])
        mode = obj('textParseModeHTML') if parse_mode == ParseMode.HTML else obj('textParseModeMarkdown', version=1)
        return self.transport.execute(obj('parseTextEntities', text=text, parse_mode=mode))

    def send_content(self, recipient, content, schedule_date=None):
        self.check_send_restriction()
        chat_id = self.resolve(recipient)
        options = obj('messageSendOptions', allow_paid_broadcast=False, paid_message_star_count=0)
        send_at = int(schedule_date.timestamp()) if schedule_date else None
        if send_at is not None:
            if send_at - time.time() < 10:
                raise RPCError('Telegram needs at least 10 seconds to schedule a message')
            options['scheduling_state'] = obj('messageSchedulingStateSendAtDate', send_date=send_at, repeat_period=0)
        try:
            result = self.request('sendMessage', timeout=120, chat_id=chat_id, options=options, input_message_content=content)
            if result.get('@type') != 'message' or result.get('chat_id') != chat_id or not result.get('id'):
                raise UncertainDelivery('Unexpected TDLib delivery response; review before retry')
            state = result.get('sending_state') or {}
            if state.get('@type') == 'messageSendingStateFailed':
                check_response(state['error'])
            if state.get('@type') == 'messageSendingStatePending':
                key = (chat_id, result['id'])
                self.wait(lambda: key in self.send_results, 120)
                outcome = self.send_results.pop(key)
                if outcome['@type'] == 'updateMessageSendFailed':
                    check_response(outcome['error'])
                result = outcome['message']
            if result.get('sending_state') or result.get('chat_id') != chat_id or not result.get('id'):
                raise UncertainDelivery('Delivery not confirmed; review before retry')
            schedule = result.get('scheduling_state')
            if send_at is not None:
                if not schedule or schedule.get('@type') != 'messageSchedulingStateSendAtDate' or (
                    schedule.get('send_date') != send_at or schedule.get('repeat_period', 0) != 0
                ):
                    raise UncertainDelivery('Scheduled time not confirmed; check Telegram before retry')
            elif schedule is not None:
                raise UncertainDelivery('Unexpected schedule; check Telegram before retry')
            return result
        except (FloodWait, PeerFlood) as error:
            self.record_send_restriction(error)
            raise
        except TimeoutError as error:
            raise UncertainDelivery('Delivery unknown; do not retry automatically') from error

    def send_restriction_path(self):
        if self.me is None:
            return self.directory / 'send_restriction.json'
        return user_file('tdlib', 'restrictions', f'{self.me.id}.json')

    def check_send_restriction(self):
        paths = {self.directory / 'send_restriction.json', self.send_restriction_path()}
        for path in paths:
            if not path.exists():
                continue
            with path.open(encoding='utf-8') as stream:
                restriction = json.load(stream)
            if restriction.get('peer_flood'):
                raise PeerFlood('PEER_FLOOD: Telegram restricted this account; sending stopped')
            remaining = restriction.get('wait_until', 0) - time.time()
            if remaining > 0:
                raise FloodWait(int(remaining) + 1)

    def record_send_restriction(self, error):
        path = self.send_restriction_path()
        restriction = {}
        if path.exists():
            with path.open(encoding='utf-8') as stream:
                restriction = json.load(stream)
        if isinstance(error, PeerFlood):
            restriction['peer_flood'] = True
        else:
            restriction['wait_until'] = max(restriction.get('wait_until', 0), time.time() + error.value)
        atomic_json(path, restriction)

    def send_message(self, chat_id, text, parse_mode=ParseMode.HTML, disable_web_page_preview=False, schedule_date=None):
        content = obj('inputMessageText', text=self.formatted(text, parse_mode),
                      link_preview_options=obj('linkPreviewOptions', is_disabled=disable_web_page_preview))
        return self.send_content(chat_id, content, schedule_date)

    def send_media(self, chat_id, path, kind, caption=None, parse_mode=ParseMode.HTML, schedule_date=None):
        field = kind.lower()
        media = obj('input' + kind, **{field: obj('inputFileLocal', path=str(Path(path).resolve()))})
        content = obj('inputMessage' + kind, **{field: media}, caption=self.formatted(caption, parse_mode))
        return self.send_content(chat_id, content, schedule_date)


def open_client(session_name, api_id, api_hash, start_client=True):
    client = Client(session_name, api_id, api_hash)
    if start_client:
        return client.start()
    client.connect()
    return client


class AsyncClient(Client):
    async def start(self):
        return super().start()

    async def stop(self):
        return super().stop()

    async def disconnect(self):
        return super().stop()

    async def get_chat(self, recipient):
        return Client.get_chat(self, recipient)

    async def join_chat(self, target):
        return Client.join_chat(self, target)

    async def get_chat_members(self, chat_id, filter=None):
        for member in Client.get_chat_members(self, chat_id, filter):
            yield member

    async def get_chat_history(self, chat_id):
        for message in Client.get_chat_history(self, chat_id):
            yield message


def account_session_name(account):
    if account.get('session_name'):
        return account['session_name']
    phone = re.sub(r'\D', '', str(account.get('phone', '')))
    if not phone:
        raise AuthorizationRequired('Account has no session or phone identifier')
    return str(user_file('sessions', phone))


def verify_user_identity(user, account):
    expected_id = account.get('user_id')
    expected_phone = re.sub(r'\D', '', str(account.get('phone') or ''))
    actual_phone = re.sub(r'\D', '', str(user.phone_number or ''))
    if expected_id is not None and int(expected_id) != user.id:
        raise AuthorizationRequired('Telegram account does not match the selected account')
    if expected_id is None and expected_phone and expected_phone != actual_phone:
        raise AuthorizationRequired('Telegram phone does not match the selected account')


def client_for_account(account, asynchronous=False):
    session_name = account.get('tdlib_session_name') or account_session_name(account)
    if not account.get('user_id') and not account.get('phone'):
        raise AuthorizationRequired('Account identity is unavailable; authorize the account again')
    client_type = AsyncClient if asynchronous else Client
    client = client_type(session_name, account['api_id'], account_api_hash(account))
    client.expected_account = account
    return client


def account_api_hash(account):
    if account.get('api_hash'):
        return account['api_hash']
    import keyring
    value = keyring.get_password('TGFlow API credentials', str(account_directory(account_session_name(account))))
    if not value:
        raise AuthorizationRequired('API credentials unavailable; reconnect account')
    return value


def store_account_api_hash(account):
    import keyring
    stored = dict(account)
    value = stored.pop('api_hash', None)
    if value:
        keyring.set_password('TGFlow API credentials', str(account_directory(account_session_name(stored))), value)
    return stored
