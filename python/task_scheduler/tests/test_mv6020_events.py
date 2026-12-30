from unittest.mock import MagicMock

import pytest

from python.task_scheduler import mv6020_events as service


class TestProcessPendingMv6020Events:
    @pytest.fixture(autouse=True)
    def configure_verbose_logging(self, monkeypatch):
        monkeypatch.setattr(service.logging, "verbose", MagicMock(), raising=False)

    def test_publishes_and_marks_pending_event_queued(self, monkeypatch):
        app = MagicMock()
        db = MagicMock()
        event = {
            'submission_event_id': 7,
            'event_id': 42,
            'submission_id': 42,
            'Key': 'bucket/form.pdf',
            'FormType': 'MV6020',
        }
        writer = MagicMock()
        monkeypatch.setattr(service, 'RabbitMQ', MagicMock(return_value=writer))
        monkeypatch.setattr(
            service,
            'query_pending_mv6020_events',
            MagicMock(return_value=(True, None, [event])),
        )
        queue_mock = MagicMock(return_value=(True, ''))
        update_mock = MagicMock(return_value=(True, None))
        monkeypatch.setattr(service, 'add_to_mv6020_queue', queue_mock)
        monkeypatch.setattr(service, 'update_mv6020_event_status', update_mock)

        result = service.process_pending_mv6020_events(app, db)

        assert result is True
        queue_mock.assert_called_once_with(app, writer, event)
        update_mock.assert_called_once_with(app, db, 7, 'queued')

    def test_does_not_mark_event_when_publish_fails(self, monkeypatch):
        app = MagicMock()
        db = MagicMock()
        event = {'submission_event_id': 7, 'submission_id': 42}
        monkeypatch.setattr(
            service,
            'query_pending_mv6020_events',
            MagicMock(return_value=(True, None, [event])),
        )
        monkeypatch.setattr(service, 'RabbitMQ', MagicMock(return_value=MagicMock()))
        monkeypatch.setattr(
            service,
            'add_to_mv6020_queue',
            MagicMock(return_value=(False, 'queue unavailable')),
        )
        update_mock = MagicMock()
        monkeypatch.setattr(service, 'update_mv6020_event_status', update_mock)

        result = service.process_pending_mv6020_events(app, db)

        assert result is True
        update_mock.assert_not_called()

    def test_returns_true_when_no_pending_events(self, monkeypatch):
        app = MagicMock()
        db = MagicMock()
        monkeypatch.setattr(
            service,
            'query_pending_mv6020_events',
            MagicMock(return_value=(False, 'No pending MV6020 ODW events found', None)),
        )
        rabbit_mock = MagicMock()
        monkeypatch.setattr(service, 'RabbitMQ', rabbit_mock)

        result = service.process_pending_mv6020_events(app, db)

        assert result is True
        rabbit_mock.assert_not_called()
