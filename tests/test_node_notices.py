"""Committed learning receipts => silent all-mode node notices, no real inference."""
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from completion_notices import CompletionNotices
from node_notices import publish_node_notice
from tests import test_advanced_app_startup as fixtures


class NodeNoticeTests(unittest.TestCase):
    @staticmethod
    def pending(identifier=1):
        return {'ok': True, 'created': True, 'id': identifier, 'proposal_id': identifier,
                'status': 'pending', 'pending': True, 'summary': 'PRIVATE BODY',
                'memory_active': False}

    def test_committed_node_all_modes_generic_private_safe_and_deduplicated(self):
        for mode in ('central', 'panel', 'compact'):
            app = SimpleNamespace(completion_notices=CompletionNotices(), _central_layout=mode)
            with patch('compact_popup.show_notice') as popup:
                item = publish_node_notice(app, self.pending())
                self.assertIn('aguarda sua revisão', item['title'])
                popup.assert_called_once_with(app, item, compact_only=False)
                self.assertNotIn('PRIVATE BODY', str(item))
                self.assertIsNone(publish_node_notice(app, self.pending()))
                popup.assert_called_once()

    def test_duplicate_failed_invalid_and_not_committed_never_claim_new_node(self):
        app = SimpleNamespace(completion_notices=CompletionNotices())
        bad = [None, 'summary', {}, {**self.pending(), 'created': False},
               {**self.pending(), 'ok': False}, {**self.pending(), 'status': 'unchanged'},
               {**self.pending(), 'proposal_id': True}, {**self.pending(), 'proposal_id': '1'},
               {**self.pending(), 'proposal_id': 0},
               {**self.pending(), 'status': 'approved', 'memory_active': False}]
        with patch('compact_popup.show_notice') as popup:
            for receipt in bad:
                self.assertIsNone(publish_node_notice(app, receipt), receipt)
            popup.assert_not_called()
            self.assertEqual(app.completion_notices.snapshot(), [])

    def test_approved_receipt_does_not_pretend_pending_approval(self):
        app = SimpleNamespace(completion_notices=CompletionNotices())
        with patch('compact_popup.show_notice') as popup:
            receipt = {**self.pending(), 'status': 'approved', 'pending': False, 'memory_active': True}
            item = publish_node_notice(app, receipt)
            self.assertIn('aprovada', item['title'])
            self.assertNotIn('aguarda', item['title'])
            popup.assert_called_once_with(app, item, compact_only=False)

    def test_actual_app_local_and_live_event_routes_preserve_receipts(self):
        with fixtures.AdvancedAppStartupTests().host() as host:
            app = host.app
            receipt = self.pending()
            with patch.object(app, '_node_notice') as notify:
                app.events.put(('node_proposed', receipt))
                app.poll()
                notify.assert_called_once_with(receipt)
                notify.reset_mock()
                app._pipeline_result_queue.put(('learning_pending', receipt))
                app._poll_pipeline()
                notify.assert_called_once_with(receipt)
                notify.reset_mock()
                app.live_job = object()
                app.events.put(('live_event', (app.live_job, 'learning_pending', receipt)))
                app.poll()
                notify.assert_called_once_with(receipt)

    def test_economic_learning_worker_enqueues_only_new_receipts_not_ui_callbacks(self):
        from tests.test_app_integration import AppIntegrationTests
        # Use actual temporary learning store/policy through that test's fixture.
        fixture = AppIntegrationTests()
        fixture.setUp()
        try:
            app = fixture.app
            candidate = fixture.candidate()
            self.assertEqual(app._queue_economic_learning([candidate], fixture.policy(), fixture.turn(), fixture.stop), 1)
            kind, receipt = app.events.get_nowait()
            self.assertEqual(kind, 'node_proposed')
            self.assertIs(receipt['created'], True)
            self.assertEqual(receipt['status'], 'pending')
            self.assertEqual(app._queue_economic_learning([candidate], fixture.policy(), fixture.turn(), fixture.stop), 1)
            self.assertTrue(app.events.empty())
        finally:
            fixture.doCleanups()


if __name__ == '__main__':
    unittest.main()
