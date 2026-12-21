import json
import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from filelock import FileLock
from unittest.mock import Mock, patch

from broadcast_state import BroadcastState
from tdlib_client import AsyncClient, Client, FloodWait, NativeTransport, PeerFlood, UncertainDelivery, ParseMode, RPCError, AuthorizationRequired, account_session_name, obj


class FakeTransport:
    def __init__(self, outcome='success'):
        self.outcome = outcome
        self.sent = []
        self.client = None
        self.updates = []

    def create(self, client):
        self.client = client
        return 10

    def execute(self, request):
        return obj('formattedText', text=request['text'], entities=[])

    def send(self, client_id, request):
        self.sent.append(request)
        kind = request['@type']
        extra = request.get('@extra')
        if kind == 'close':
            self.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateClosed')))
            return
        response = obj('ok')
        if kind == 'getAuthorizationState':
            self.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateWaitTdlibParameters')))
        elif kind == 'setTdlibParameters':
            self.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateWaitPhoneNumber')))
        elif kind == 'requestQrCodeAuthentication':
            self.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateWaitOtherDeviceConfirmation', link='tg://login?token=synthetic')))
        elif kind == 'sendMessage':
            if self.outcome == 'flood':
                response = obj('error', code=429, message='FLOOD_WAIT_120')
            elif self.outcome == 'peer':
                response = obj('error', code=400, message='PEER_FLOOD')
            elif self.outcome == 'timeout':
                return
            else:
                response = obj('message', id=1, chat_id=request['chat_id'], sending_state=obj('messageSendingStatePending'))
                self.updates.append(obj('updateMessageSendSucceeded', old_message_id=1, message=obj('message', id=2, chat_id=request['chat_id'])))
        if extra:
            response['@extra'] = extra
            self.updates.append(response)

    def pump(self, timeout):
        if self.updates:
            self.client.receive(self.updates.pop(0))


class TestTDLib(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def client(self, outcome='success'):
        transport = FakeTransport(outcome)
        client = Client('test', 123, 'example', transport, lambda _: 'example')
        client.directory = self.directory / 'account'
        client.connect()
        self.addCleanup(client.stop)
        return client, transport

    def test_qr_flow_and_lock_cleanup(self):
        client, transport = self.client()
        self.assertEqual(client.state['@type'], 'authorizationStateWaitPhoneNumber')
        client.request('requestQrCodeAuthentication', other_user_ids=[])
        self.assertEqual(client.state['@type'], 'authorizationStateWaitOtherDeviceConfirmation')
        self.assertTrue(client.state['link'].startswith('tg://login'))
        client.stop()
        self.assertIsNone(client.client_id)
        self.assertIsNone(client._file_lock)
        self.assertEqual(transport.sent[-1]['@type'], 'close')

    def test_send_waits_for_server_confirmation(self):
        client, transport = self.client()
        result = client.send_message(-100123, 'hello')
        self.assertEqual(result['id'], 2)
        sends = [request for request in transport.sent if request['@type'] == 'sendMessage']
        self.assertEqual(len(sends), 1)
        self.assertFalse(sends[0]['options']['allow_paid_broadcast'])

    def test_scheduling_too_close_cannot_send_immediately(self):
        client, transport = self.client()
        start = datetime.now(timezone.utc) + timedelta(seconds=8)
        with self.assertRaises(RPCError):
            client.send_message(1, 'hello', schedule_date=start)
        self.assertFalse(any(request['@type'] == 'sendMessage' for request in transport.sent))

    def test_pending_message_that_loses_schedule_needs_review(self):
        client, transport = self.client()
        start = datetime.now(timezone.utc) + timedelta(hours=1)
        with self.assertRaises(UncertainDelivery):
            client.send_message(1, 'hello', schedule_date=start)
        self.assertEqual(sum(request['@type'] == 'sendMessage' for request in transport.sent), 1)

    def test_confirmed_schedule_must_match_time_and_not_repeat(self):
        client, _ = self.client()
        start = datetime.now(timezone.utc) + timedelta(hours=1)
        stamp = int(start.timestamp())
        state = obj('messageSchedulingStateSendAtDate', send_date=stamp, repeat_period=0)
        reply = obj('message', id=2, chat_id=1, scheduling_state=state)
        with patch.object(client, 'request', return_value=reply):
            self.assertEqual(client.send_message(1, 'hello', schedule_date=start)['id'], 2)
            for changed in ({'send_date': stamp + 60}, {'repeat_period': 86400}):
                reply['scheduling_state'] = {**state, **changed}
                with self.subTest(changed=changed), self.assertRaises(UncertainDelivery):
                    client.send_message(1, 'hello', schedule_date=start)

    def test_schedule_is_verified_after_pending_update(self):
        client, _ = self.client()
        start = datetime.now(timezone.utc) + timedelta(hours=1)
        stamp = int(start.timestamp())
        state = obj('messageSchedulingStateSendAtDate', send_date=stamp, repeat_period=0)
        pending = obj('message', id=7, chat_id=1, sending_state=obj('messageSendingStatePending'))
        for changed in ({}, {'send_date': stamp + 120}, {'repeat_period': 86400}):
            final = obj('message', id=8, chat_id=1, scheduling_state={**state, **changed})
            client.receive(obj('updateMessageSendSucceeded', old_message_id=7, message=final))
            with self.subTest(changed=changed), patch.object(client, 'request', return_value=pending) as request:
                if changed:
                    with self.assertRaises(UncertainDelivery):
                        client.send_message(1, 'hello', schedule_date=start)
                else:
                    self.assertEqual(client.send_message(1, 'hello', schedule_date=start), final)
                self.assertEqual(request.call_args.kwargs['options']['scheduling_state'], state)
                request.assert_called_once()

    def test_immediate_message_with_unexpected_schedule_needs_review(self):
        client, _ = self.client()
        reply = obj('message', id=7, chat_id=1, scheduling_state=obj('messageSchedulingStateSendWhenOnline'))
        with patch.object(client, 'request', return_value=reply), self.assertRaises(UncertainDelivery):
            client.send_message(1, 'hello')

    def test_empty_message_is_not_a_confirmed_send(self):
        from delivery import send_recipient
        client, transport = self.client()
        with self.assertRaises(RPCError):
            send_recipient(client, 1, '   ', [], None, False)
        self.assertFalse(any(request['@type'] == 'sendMessage' for request in transport.sent))

    def test_media_only_still_works_without_text(self):
        from delivery import send_recipient
        media = self.directory / 'image.jpg'
        media.touch()
        client = Mock()
        client.cancelled.return_value = False
        client.formatted.return_value = {'text': ''}
        send_recipient(client, 1, '', [str(media)], None, False)
        client.send_media.assert_called_once()
        client.send_message.assert_not_called()

    def test_peer_flood_persists_across_clients(self):
        client, transport = self.client('peer')
        with self.assertRaises(PeerFlood):
            client.send_message(1, 'hello')
        client.stop()
        new_client, new_transport = self.client()
        with self.assertRaises(PeerFlood):
            new_client.send_message(2, 'hello')
        self.assertFalse(any(request['@type'] == 'sendMessage' for request in new_transport.sent))

    def test_flood_wait_persists(self):
        client, transport = self.client('flood')
        with self.assertRaises(FloodWait) as error:
            client.send_message(1, 'hello')
        self.assertEqual(error.exception.value, 120)
        with self.assertRaises(FloodWait):
            client.send_message(2, 'hello')
        self.assertEqual(len([request for request in transport.sent if request['@type'] == 'sendMessage']), 1)

    def test_late_peer_flood_is_persisted_even_without_pending_request(self):
        client, transport = self.client()
        client.receive(obj('updateMessageSendFailed', old_message_id=12,
                           message=obj('message', id=13, chat_id=1),
                           error=obj('error', code=400, message='PEER_FLOOD')))
        with self.assertRaises(PeerFlood):
            client.send_message(2, 'hello')
        self.assertFalse(any(request['@type'] == 'sendMessage' for request in transport.sent))

    def test_late_flood_wait_is_persisted_even_without_pending_request(self):
        client, transport = self.client()
        client.receive(obj('updateMessageSendFailed', old_message_id=12,
                           message=obj('message', id=13, chat_id=1),
                           error=obj('error', code=429, message='Too Many Requests: retry after 80')))
        with self.assertRaises(FloodWait):
            client.send_message(2, 'hello')
        self.assertFalse(any(request['@type'] == 'sendMessage' for request in transport.sent))

    def test_late_rpc_error_still_stops_sending(self):
        client, transport = self.client()
        client.receive(obj('error', code=429, message='FLOOD_WAIT_90', **{'@extra': 'expired-request'}))
        with self.assertRaises(FloodWait):
            client.send_message(2, 'hello')
        self.assertFalse(any(request['@type'] == 'sendMessage' for request in transport.sent))

    def test_join_requires_explicit_success_and_uses_chat_id(self):
        for client_type in (Client, AsyncClient):
            client = client_type('synthetic', 123, 'example')
            request = Mock(return_value=obj('chatJoinResultSuccess', chat_id=-100123))
            with patch.object(client, 'request', request), patch.object(Client, 'get_chat', return_value=SimpleNamespace(id=-100123)) as get_chat:
                result = client.join_chat('https://t.me/+synthetic')
                if isinstance(client, AsyncClient):
                    result = asyncio.run(result)
                self.assertEqual(result.id, -100123)
                request.assert_called_once_with('joinChatByInviteLink', invite_link='https://t.me/+synthetic')
                get_chat.assert_called_once_with(client, -100123)

    def test_public_join_uses_confirmed_chat_id(self):
        for client_type in (Client, AsyncClient):
            client = client_type('synthetic', 123, 'example')
            request = Mock(return_value=obj('chatJoinResultSuccess', chat_id=-100456))
            with patch.object(client, 'request', request), patch.object(Client, 'get_chat', side_effect=[SimpleNamespace(id=-100123), SimpleNamespace(id=-100456)]):
                result = client.join_chat('@synthetic')
                if isinstance(client, AsyncClient):
                    result = asyncio.run(result)
                request.assert_called_once_with('joinChat', chat_id=-100123)
                self.assertEqual(result.id, -100456)

    def test_join_pending_declined_or_guard_bot_is_not_success(self):
        for client_type in (Client, AsyncClient):
            client = client_type('synthetic', 123, 'example')
            for status in ('chatJoinResultRequestSent', 'chatJoinResultGuardBotApprovalRequired', 'chatJoinResultDeclined'):
                with patch.object(client, 'request', return_value=obj(status)), patch.object(Client, 'get_chat') as get_chat:
                    with self.assertRaises(RPCError):
                        result = client.join_chat('https://t.me/+synthetic')
                        if isinstance(client, AsyncClient):
                            asyncio.run(result)
                    get_chat.assert_not_called()

    def test_dialog_listing_includes_archive_and_deduplicates(self):
        client, _ = self.client()
        def request(kind, **fields):
            if kind == 'loadChats':
                raise RPCError('TDLib 404: All chats loaded')
            return {'chat_ids': [1, 2] if fields['chat_list']['@type'] == 'chatListMain' else [2, 3]}
        with patch.object(client, 'request', side_effect=request), patch.object(client, 'get_chat', side_effect=lambda chat_id: SimpleNamespace(id=chat_id, raw={})):
            self.assertEqual([dialog.chat.id for dialog in client.get_dialogs()], [1, 2, 3])

    def test_wrong_authorized_account_cannot_start(self):
        client, _ = self.client()
        client.state = obj('authorizationStateReady')
        client.expected_account = {'user_id': 123, 'phone': '+12345'}
        with patch.object(client, 'get_me', return_value=SimpleNamespace(id=987, phone_number='98765')):
            with self.assertRaises(AuthorizationRequired):
                client.start()
        self.assertIsNone(client.client_id)

    def test_pinned_tdlib_media_request_shape(self):
        client, transport = self.client()
        for kind in ('Photo', 'Video', 'Audio', 'Document'):
            client.send_media(1, 'synthetic', kind)
            content = next(request['input_message_content'] for request in reversed(transport.sent) if request['@type'] == 'sendMessage')
            self.assertEqual(content[kind.lower()]['@type'], 'input' + kind)
            self.assertEqual(content[kind.lower()][kind.lower()]['@type'], 'inputFileLocal')

    def test_uncertain_send_never_retries(self):
        client, transport = self.client('timeout')
        with patch.object(client, 'wait', side_effect=TimeoutError):
            with self.assertRaises(UncertainDelivery):
                client.send_message(1, 'hello')
        self.assertEqual(len([request for request in transport.sent if request['@type'] == 'sendMessage']), 1)

    def test_flood_wait_retries_only_rejected_media_part(self):
        from delivery import send_recipient
        first = self.directory / 'first.jpg'
        second = self.directory / 'second.jpg'
        first.touch()
        second.touch()
        client = Mock()
        client.cancelled.return_value = False
        client.formatted.return_value = {'text': 'caption'}
        client.send_media.side_effect = [True, FloodWait(5), True]
        wait = Mock()
        send_recipient(client, 1, 'caption', [str(first), str(second)], None, False, 10, wait)
        self.assertEqual([call.args[1] for call in client.send_media.call_args_list], [str(first), str(second), str(second)])
        wait.assert_called_once_with(6)
        client.send_message.assert_not_called()

    def test_uncertain_media_is_not_retried_or_followed_by_text(self):
        from delivery import send_recipient
        media = self.directory / 'file.jpg'
        media.touch()
        client = Mock()
        client.cancelled.return_value = False
        client.formatted.return_value = {'text': 'caption'}
        client.send_media.side_effect = UncertainDelivery('Unknown')
        wait = Mock()
        with self.assertRaises(UncertainDelivery):
            send_recipient(client, 1, 'caption', [str(media)], None, False, 10, wait)
        client.send_media.assert_called_once()
        client.send_message.assert_not_called()
        wait.assert_not_called()

    def test_queue_records_attempt_before_send(self):
        accounts = [{'name': 'test', 'api_hash': 'secret', 'api_id': 123, 'recipients': ['a', 'b']}]
        with patch('broadcast_state.USER_DATA_DIR', self.directory):
            state = BroadcastState('test', accounts, 'hello')
            self.assertTrue(state.begin_attempt('test', 'a'))
            recovered = BroadcastState.load('test')
            self.assertFalse(recovered.begin_attempt('test', 'a'))
            self.assertTrue(recovered.begin_attempt('test', 'b'))
            recovered.mark_message_sent('test', 'b', 1)
            path = recovered.save()
            data = json.loads(path.read_text())
            self.assertNotIn('api_hash', data['accounts_info'][0])
            self.assertEqual(recovered.get_unattempted_messages('test', ['a', 'b']), [])

    def test_lock_contention_cannot_overwrite_active_queue(self):
        cwd = os.getcwd()
        try:
            from main import OptimizedBroadcastWorker
            from mini_broadcast import MiniBroadcastWorker
        finally:
            os.chdir(cwd)
        accounts = [{'name': 'test', 'session_name': 'synthetic', 'recipients': ['a', 'b']}]
        with patch('broadcast_state.USER_DATA_DIR', self.directory), patch('main.USER_DATA_DIR', self.directory), patch('mini_broadcast.USER_DATA_DIR', self.directory):
            for worker_type in (OptimizedBroadcastWorker, MiniBroadcastWorker):
                worker = worker_type(accounts, 'hello')
                state = BroadcastState(worker_type.__name__, accounts, 'hello')
                state.save()
                worker.broadcast_state = BroadcastState.load(state.session_id)
                worker.session_id = state.session_id
                state.begin_attempt('test', 'a')
                with FileLock(str(self.directory / 'broadcast.lock')):
                    worker.run()
                restored = BroadcastState.load(state.session_id)
                self.assertTrue(restored.is_attempted('test', 'a'))

    def test_legacy_account_reconnect_updates_only_selected_record(self):
        cwd = os.getcwd()
        try:
            from main import TelegramApp
            os.chdir(self.directory)
            records = [{'name': 'legacy', 'phone': '+12345', 'api_id': 123, 'api_hash': 'example'},
                       {'name': 'neighbor', 'phone': '+54321', 'api_id': 123, 'api_hash': 'example'}]
            Path('accounts.json').write_text(json.dumps(records))
            account = {**records[0], 'session_name': account_session_name(records[0]), 'tdlib_session_name': 'new-isolated', 'user_id': 12345}
            window = SimpleNamespace(load_accounts=Mock())
            with patch('main.store_account_api_hash', side_effect=lambda value: {k: v for k, v in value.items() if k != 'api_hash'}):
                TelegramApp.save_account(window, account, (0, records[0]))
            result = json.loads(Path('accounts.json').read_text())
            self.assertEqual(result[0]['user_id'], 12345)
            self.assertEqual(result[0]['tdlib_session_name'], 'new-isolated')
            self.assertNotIn('api_hash', result[0])
            self.assertEqual(result[1], records[1])
        finally:
            os.chdir(cwd)

    def test_auth_save_failure_does_not_show_success(self):
        cwd = os.getcwd()
        try:
            from main import TelegramApp
        finally:
            os.chdir(cwd)
        window = SimpleNamespace(auth_dialog=Mock(), account_data={'name': 'test'}, auth_replacement=None,
                                 save_account=Mock(side_effect=OSError('synthetic persistence failure')))
        with patch('main.QMessageBox') as messages:
            TelegramApp.handle_auth_response(window, True, 'SUCCESS', {'name': 'test', 'phone': '+12345', 'user_id': 12345})
            messages.warning.assert_called_once()
            messages.information.assert_not_called()

    def test_native_routes_two_clients_without_authorization(self):
        transport = NativeTransport()
        clients = [Client(str(index), 123, 'example', transport) for index in range(2)]
        for client in clients:
            client.client_id = transport.create(client)
        try:
            for client in reversed(clients):
                result = client.request('getAuthorizationState')
                self.assertEqual(result['@client_id'], client.client_id)
                self.assertEqual(result['@type'], 'authorizationStateWaitTdlibParameters')
        finally:
            for client in clients:
                client.stop()
        self.assertEqual(transport.clients, {})

    def test_auth_worker_refresh_qr_then_password(self):
        cwd = os.getcwd()
        try:
            from main import TelegramAuthWorker
        finally:
            os.chdir(cwd)

        class AuthTransport(FakeTransport):
            def send(self, client_id, request):
                kind = request['@type']
                if kind == 'getMe':
                    self.updates.append(obj('user', id=999, first_name='Synthetic', phone_number='12345', **{'@extra': request['@extra']}))
                    return
                super().send(client_id, request)
                if kind == 'checkAuthenticationPassword':
                    self.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateReady')))

        transport = AuthTransport()
        worker = TelegramAuthWorker('synthetic', 123, 'example', '', True)
        worker.client = Client('synthetic', 123, 'example', transport, lambda _: 'example')
        worker.client.directory = self.directory / 'auth'
        links = []
        results = []
        def display(link):
            links.append(link)
            if len(links) == 1:
                transport.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateWaitOtherDeviceConfirmation', link='tg://login?token=refresh')))
            else:
                transport.updates.append(obj('updateAuthorizationState', authorization_state=obj('authorizationStateWaitPassword')))

        worker.qr.connect(display)

        def respond(success, status, data):
            results.append((success, status))
            if status == 'NEED_PASSWORD':
                worker.submit_password.emit('synthetic password')

        worker.result.connect(respond)
        worker.run()
        self.assertEqual(links, ['tg://login?token=synthetic', 'tg://login?token=refresh'])
        self.assertEqual(results, [(True, 'NEED_PASSWORD'), (True, 'SUCCESS')])
        self.assertIsNone(worker.client.client_id)

    def test_native_without_authentication(self):
        transport = NativeTransport()
        client = Client('test', 123, 'example', transport)
        client.client_id = transport.create(client)
        try:
            result = client.request('getAuthorizationState')
            self.assertEqual(result['@type'], 'authorizationStateWaitTdlibParameters')
            formatted = client.formatted('<b>hello</b>', ParseMode.HTML)
            self.assertEqual(formatted['text'], 'hello')
            self.assertEqual(formatted['entities'][0]['type']['@type'], 'textEntityTypeBold')
        finally:
            client.stop()
        self.assertIsNone(client.client_id)
