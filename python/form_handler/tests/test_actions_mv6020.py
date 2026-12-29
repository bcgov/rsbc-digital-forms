from types import SimpleNamespace
from unittest.mock import MagicMock

from python.form_handler import actions_mv6020 as service


def test_handle_mv6020_delivery_failure_sends_retry_to_hold_queue(monkeypatch):
    config = SimpleNamespace(
        MV6020_ODW_MAX_RETRIES=5,
        MV6020_ODW_HOLD_QUEUE='df-mv6020-events-hold',
        MV6020_ODW_FAIL_QUEUE_PERS='df-mv6020-events-fail-persistent',
        ENCRYPT_KEY='secret',
    )
    writer = MagicMock()
    writer.publish_confirmed.return_value = True
    app = MagicMock()
    db = MagicMock()
    monkeypatch.setattr(service, '_update_mv6020_status', MagicMock(return_value=(True, {
        'submission_id': 42,
        'submission_event_id': 7,
        'MV6020': {'status': 'retrying'},
    })))

    args = {
        'config': config,
        'writer': writer,
        'app': app,
        'db': db,
        'submission_id': 42,
        'submission_event_id': 7,
        'message': {'submission_id': 42, 'submission_event_id': 7},
        'error': {'retryable': True},
    }
    result, out = service.handle_mv6020_delivery_failure(**args)

    assert result is True
    assert out['message']['mv6020_retry_count'] == 1
    writer.publish_confirmed.assert_called_once()
    assert writer.publish_confirmed.call_args.args[0] == 'df-mv6020-events-hold'


def test_handle_mv6020_delivery_failure_publishes_terminal_error(monkeypatch):
    config = SimpleNamespace(
        MV6020_ODW_MAX_RETRIES=5,
        MV6020_ODW_HOLD_QUEUE='df-mv6020-events-hold',
        MV6020_ODW_FAIL_QUEUE_PERS='df-mv6020-events-fail-persistent',
        ENCRYPT_KEY='secret',
    )
    writer = MagicMock()
    writer.publish_confirmed.return_value = True
    monkeypatch.setattr(service, '_update_mv6020_status', MagicMock(return_value=(True, {
        'submission_id': 42,
        'submission_event_id': 7,
        'MV6020': {'status': 'error'},
    })))

    args = {
        'config': config,
        'writer': writer,
        'submission_id': 42,
        'submission_event_id': 7,
        'message': {'submission_id': 42, 'mv6020_retry_count': 5},
        'error': {'retryable': True},
    }
    result, out = service.handle_mv6020_delivery_failure(**args)

    assert result is True
    assert out['message']['mv6020_retry_count'] == 5
    assert writer.publish_confirmed.call_args.args[0] == 'df-mv6020-events-fail-persistent'
