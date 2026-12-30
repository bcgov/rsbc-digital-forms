"""
Unit tests for python.form_handler.actions_odw
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from datetime import date, datetime, time
from types import SimpleNamespace

import python.form_handler.actions_odw as actions_odw


class TestSendToOdw:
    """Tests for actions_odw.send_to_odw()"""

    @pytest.mark.parametrize("event_type, ride_func", [
        ("vi", "vi_event"),
        ("12h", "twelve_hours_event"),
        ("24h", "twenty_four_hours_event"),
        ("irp", "irp_event"),
        ("mv6020", "mv6020_event"),
    ])
    def test_dispatches_to_ride_event(self, event_type, ride_func):
        with patch.object(actions_odw.ride_actions, ride_func, return_value=(True, {})) as mock_func:
            result = actions_odw.send_to_odw(event_type=event_type, message={'event_id': 1})
        mock_func.assert_called_once_with(event_type=event_type, message={'event_id': 1})
        assert result == (True, {})

    def test_unknown_event_type_returns_true(self):
        with patch.object(actions_odw.ride_actions, "irp_event") as mock_irp:
            flag, args = actions_odw.send_to_odw(event_type='unknown')
        mock_irp.assert_not_called()
        assert flag is True


def test_mv6020_payload_contains_approved_fields_and_location():
    submission = SimpleNamespace(created_dt=datetime(2026, 12, 21, 18, 30))
    collision = SimpleNamespace(
        collision_case_num='CASE-12345',
        police_file_num='FILE-12345',
        date_collision=date(2026, 12, 20),
        time_collision=time(14, 30),
        date_reported=date(2026, 12, 20),
        icbc_submission_date=datetime(2026, 12, 21, 18, 30),
        police_agency_code='ABC',
    )
    location = SimpleNamespace(
        city_name='Victoria',
        street_on='Douglas Street',
        street_at='Fort Street',
        street_desc='Not included',
        hwy_code='',
        hwy_route_num=None,
        segment_num=None,
        lat_decim_degrees=48.424,
        long_decim_degrees=-123.366,
    )
    details = SimpleNamespace(collision_type='2')
    agency = SimpleNamespace(vjur='123', agency_name='Example Police Department')
    officer = SimpleNamespace(badge_number='1234', display_name='Example Officer')
    response = SimpleNamespace(status_code=200, text='ok')

    with patch.object(actions_odw.ride_actions.requests, 'post', return_value=response) as post:
        with patch.object(actions_odw.ride_actions, 'ride_url', 'http://ride'), \
             patch.object(actions_odw.ride_actions, 'ride_key', 'ride-key'):
            result, args = actions_odw.ride_actions.mv6020_event(
                submission_id=12345,
                submission=submission,
                collision=collision,
                collision_location=location,
                collision_details=details,
                agency=agency,
                officer=officer,
            )

    assert result is True
    post.assert_called_once()
    endpoint = post.call_args.args[0]
    payload = post.call_args.kwargs['json']
    assert endpoint == 'http://ride/dfV2events/mv6020submitted'
    assert post.call_args.kwargs['headers'] == {'ride-api-key': 'ride-key'}
    assert payload['typeofevent'] == 'mv6020_submitted'
    assert payload['mv6020Payload']['eventID'] == 12345
    assert payload['mv6020Payload']['collisionType'] == '2'
    assert payload['locationRequestPayload']['latitude'] == 48.424
    assert payload['locationRequestPayload']['requestedAddress'] == 'Douglas Street/Fort Street, Victoria'
    assert payload['locationRequestPayload']['fullAddress'] == 'Douglas Street/Fort Street, Victoria'


@pytest.mark.parametrize(
    'street_on, street_at, city, expected',
    [
        ('Douglas Street', None, 'Victoria', 'Douglas Street, Victoria'),
        (None, 'Fort Street', 'Victoria', 'Fort Street, Victoria'),
        (' Douglas Street ', ' Fort Street ', None, 'Douglas Street/Fort Street'),
        (None, ' ', 'Victoria', 'NA'),
        ('', None, None, 'NA'),
    ],
)
def test_mv6020_address_street_and_empty_fallback(street_on, street_at, city, expected):
    location = SimpleNamespace(
        street_on=street_on,
        street_at=street_at,
        street_desc='Not included',
        city_name=city,
        hwy_code='Hwy',
        hwy_route_num='1',
        segment_num='23',
    )

    assert actions_odw.ride_actions._build_mv6020_address(location) == expected
