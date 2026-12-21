import datetime
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tdlib_client import ChatType, UncertainDelivery


class TestDeliveryReports(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        cwd = os.getcwd()
        try:
            from main import OptimizedBroadcastWorker
        finally:
            os.chdir(cwd)
        self.worker_type = OptimizedBroadcastWorker
        self.accounts = [{'name': 'demo', 'session_name': 'offline', 'recipients': ['sample']}]
        start = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)
        self.schedule = {'start_datetime_local': start, 'start_datetime_utc': start,
                         'timezone_name': 'UTC', 'message_delay_minutes': 5}

    def run_worker(self, send_error=None, stop=False, **options):
        with patch('broadcast_state.USER_DATA_DIR', self.root), patch('main.USER_DATA_DIR', self.root):
            worker = self.worker_type(self.accounts, 'test', **options)
            lines = []
            worker.log.connect(lines.append)
            if stop:
                worker.stop()
            with patch('main.client_for_account') as client, patch('delivery.send_recipient') as send:
                send.side_effect = send_error
                if options.get('dry_run'):
                    with patch('broadcast_state.BroadcastState.save') as save:
                        worker.run()
                        save.assert_not_called()
                    client.assert_not_called()
                    send.assert_not_called()
                else:
                    worker.run()
            return worker, '\n'.join(lines)

    def test_dry_run_reports_preview_without_delivery(self):
        worker, report = self.run_worker(dry_run=True)
        self.assertIn('DRY-RUN #1', report)
        self.assertNotIn('Успешно отправлено', report)
        self.assertIn('Проверено в пробном режиме:</b> 1', report)
        self.assertEqual(worker.sent_ok, 0)

    def test_scheduled_dry_run_does_not_claim_future_delivery(self):
        worker, report = self.run_worker(dry_run=True, scheduled_params=self.schedule)
        self.assertNotIn('будут отправлены', report)
        self.assertNotIn('Запланировано к отправке', report)
        self.assertIn('не отправлялись и не планировались', report)
        self.assertEqual(worker.sent_ok, 0)

    def test_confirmed_delivery_counts_recipients(self):
        worker, report = self.run_worker()
        self.assertIn('Всего лидов:</b> 1', report)
        self.assertIn('Успешно отправлено:</b> 1', report)
        self.assertEqual(worker.sent_ok, 1)

    def test_failed_scheduling_does_not_promise_delivery(self):
        worker, report = self.run_worker(send_error=TimeoutError(), scheduled_params=self.schedule)
        self.assertIn('Ошибок планирования:</b> 1', report)
        self.assertNotIn('Планирование выполнено', report)
        self.assertNotIn('будут отправлены', report)
        self.assertEqual(worker.sent_ok, 0)

    def test_confirmed_schedule_only_counts_planning(self):
        worker, report = self.run_worker(scheduled_params=self.schedule)
        self.assertIn('Запланировано к отправке:</b> 1', report)
        self.assertNotIn('Успешно отправлено', report)
        self.assertNotIn('будут отправлены', report)
        self.assertEqual(worker.sent_ok, 1)

    def test_stopped_preview_does_not_count_unprocessed_rows(self):
        worker, report = self.run_worker(stop=True, dry_run=True)
        self.assertIn('Пробный запуск остановлен', report)
        self.assertIn('Проверено в пробном режиме:</b> 0', report)
        self.assertEqual(worker.sent_ok, 0)

    def test_uncertain_schedule_is_not_retried_on_resume(self):
        worker, report = self.run_worker(send_error=UncertainDelivery('check timestamp'), scheduled_params=self.schedule)
        self.assertIn('check timestamp', report)
        with patch('broadcast_state.USER_DATA_DIR', self.root), patch('main.USER_DATA_DIR', self.root):
            restored = self.worker_type(self.accounts, 'test', scheduled_params=self.schedule)
            restored.session_id = worker.session_id
            with patch('main.client_for_account') as client, patch('delivery.send_recipient') as send:
                restored.run()
                self.assertTrue(restored.broadcast_state.is_attempted('demo', 'sample'))
                self.assertFalse(restored.broadcast_state.is_message_sent('demo', 'sample'))
                client.assert_not_called()
                send.assert_not_called()

    def test_chat_workers_preserve_event_loop_and_release_client(self):
        import main
        import mini_broadcast
        for module in (main, mini_broadcast):
            with self.subTest(module=module.__name__):
                client = Mock(folders=[], is_connected=True)
                client.get_me.return_value.id = 1
                client.get_dialogs.return_value = [
                    SimpleNamespace(chat=SimpleNamespace(id=i, type=ChatType.GROUP, title='demo'))
                    for i in range(11)
                ]
                worker = module.ChatListWorker(self.accounts[0], batch_size=10)
                batches, errors = [], []
                worker.partial.connect(batches.append)
                worker.error.connect(errors.append)
                with patch.object(module, 'client_for_account', return_value=client), patch('asyncio.set_event_loop') as replace:
                    try:
                        worker.run()
                    finally:
                        for call in replace.call_args_list:
                            if call.args[0] and not call.args[0].is_closed():
                                call.args[0].close()
                    replace.assert_not_called()
                client.stop.assert_called_once()
                self.assertEqual(errors, [])
                self.assertEqual([len(batch) for batch in batches], [10, 1])
