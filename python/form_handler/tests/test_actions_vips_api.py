import base64
from datetime import datetime
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
import requests
import sqlalchemy as sa
from sqlalchemy.orm import Session

from python.common.enums import ErrorCode
from python.common.models.agency_crossref import AgencyCrossref
from python.common.models.city import City
from python.common.models.ilo_id_crossref import IloIdCrossRef
from python.common.models.impound_reason_codes import ImpoundReasonCodes
from python.common.models.irp_cause_crossref import IRPCauseCrossRef
from python.common.models.jurisdiction_crossref import JurisdictionCrossRef
from python.common.models.province_crossref import ProvinceCrossRef
from python.common.models.vehicle import Vehicle
from python.common.models.vehicle_colour import VehicleColour
from python.form_handler import actions_vips, actions_vips_common, actions_vips_irp, actions_vips_vi, business
from python.form_handler.actions_vips_common import VipsMappingError
from python.form_handler.helper import middle_logic


class References:
    def get(self, model, key):
        data = {
            (AgencyCrossref, 1): SimpleNamespace(vips_policedetachments_agency_id='123'),
            (JurisdictionCrossRef, 'CA_BC'): SimpleNamespace(vips_jurisdictions_objectCd='BC'),
            (ProvinceCrossRef, 'CA_BC'): SimpleNamespace(vips_province_code='BC', vips_country_code='CAN'),
            (ImpoundReasonCodes, 'EXSPEED'): SimpleNamespace(vips_value_cd='EXSPEED'),
            (IRPCauseCrossRef, 'BACFAIL'): SimpleNamespace(vips_original_cause_code='IRP90FAIL'),
        }
        return data.get((model, key))


@pytest.fixture
def data():
    event = {
        'agency_file_no': '26-123', 'vehicle_registration_no': '12345',
        'driver_given_name': 'JANE', 'driver_last_name': 'DOE',
        'driver_jurisdiction': 'CA_BC', 'driver_prov': 'CA_BC',
        'driver_address': '123 MAIN', 'driver_city': 'VICTORIA',
        'confirmation_of_service_date': datetime(2026, 12, 10, 4, 30),
    }
    return References(), event, {'first_name': 'A', 'last_name': 'OFFICER', 'badge_number': '42'}, {'id': 1}


def test_vi_payload_maps_required_fields_and_preserves_notice(data):
    session, event, user, agency = data
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True, 'driver_is_regist_owner': 'YES',
    }, user, agency)
    assert result['impoundment']['impoundmentNoticeNo'] == '00900123'
    assert result['impoundment']['originalCauseCds'] == ['EXSPEED']
    assert result['impoundment']['policeDetachmentId'] == 123
    assert result['vehicle']['registrationNo'] == '12345'
    assert result['registrations'][0]['addresses'][0]['countryNm'] == 'CAN'


def test_vi_corporate_owner_omits_personal_names(data):
    session, event, user, agency = data
    event.update(owned_by_corp=True, corporation_name='ACME LTD',
                 regist_owner_first_name='JANE', regist_owner_last_name='SMITH',
                 regist_owner_address='5 MAIN ST')
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True, 'driver_is_regist_owner': 'NO',
    }, user, agency)
    driver, owner = result['registrations']
    assert driver['firstGivenNm'] == 'JANE'
    assert owner['registrationRoleCd'] == 'REGOWN'
    assert owner['organizationNm'] == 'ACME LTD'
    assert not {'firstGivenNm', 'secondGivenNm', 'thirdGivenNm', 'surnameNm'} & owner.keys()
    assert owner['addresses'][0]['registrationAddressTypeCd'] == 'BUSI'


@pytest.mark.parametrize('name', [None, '', '   '])
def test_vi_corporate_owner_requires_organization_name(data, name):
    session, event, user, agency = data
    event.update(owned_by_corp=True, corporation_name=name, regist_owner_first_name='JANE')
    with pytest.raises(VipsMappingError, match='corporation name'):
        actions_vips_vi.build_payload(session, event, {
            'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
            'excessive_speed': True, 'driver_is_regist_owner': 'NO',
        }, user, agency)


def test_vi_individual_owner_omits_organization_name(data):
    session, event, user, agency = data
    event.update(owned_by_corp=False, corporation_name='STALE CORP',
                 regist_owner_first_name='JOHN', regist_owner_last_name='SMITH')
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True, 'driver_is_regist_owner': 'NO',
    }, user, agency)
    owner = result['registrations'][1]
    assert owner['firstGivenNm'] == 'JOHN'
    assert owner['surnameNm'] == 'SMITH'
    assert 'organizationNm' not in owner


@pytest.mark.parametrize('stored,expected', [
    ('{BLK}', 'Black'),
    ('{BLK,BLU}', 'Black, Blue'),
    ('{ BLU, BLK }', 'Blue, Black'),
    (['BLK', 'BLU'], 'Black, Blue'),
    ('{}', None),
    (None, None),
])
def test_vi_vehicle_colour_display_names(data, stored, expected):
    references, event, user, agency = data
    session = Mock()
    session.get.side_effect = lambda model, key: (
        {'BLK': VehicleColour(code='BLK', display_name='Black'),
         'BLU': VehicleColour(code='BLU', display_name='Blue')}.get(key)
        if model == VehicleColour else references.get(model, key)
    )
    event['vehicle_colour'] = stored
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True,
    }, user, agency)
    assert result['vehicle'].get('vehicleColourTxt') == expected


def test_vi_missing_optional_colour_is_logged_and_omitted(data, caplog):
    session, event, user, agency = data
    event['vehicle_colour'] = '{UNKNOWN}'
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True,
    }, user, agency)
    assert 'vehicleColourTxt' not in result['vehicle']
    assert 'No optional vehicle colour mapping for UNKNOWN' in caplog.text


def test_vi_known_colour_is_kept_when_another_is_unmapped(data, caplog):
    references, event, user, agency = data
    session = Mock()
    session.get.side_effect = lambda model, key: (
        VehicleColour(code='BLK', display_name='Black') if key == 'BLK' else None
    ) if model == VehicleColour else references.get(model, key)
    event['vehicle_colour'] = '{BLK,UNKNOWN}'
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True,
    }, user, agency)
    assert result['vehicle']['vehicleColourTxt'] == 'Black'
    assert 'No optional vehicle colour mapping for UNKNOWN' in caplog.text


def test_irp_payload_uses_pacific_service_date_and_mapped_cause(data):
    session, event, user, agency = data
    result = actions_vips_irp.build_payload(session, event, {
        'irp_number': '219001234', 'driver_licence_seized': 'NO', 'irp_prohibition_type': 'BACFAIL',
    }, user, agency)
    prohibition = result['prohibition']
    assert 'effectiveDt' not in prohibition
    assert prohibition['noticeServedDt'] == '2026-12-09'
    assert prohibition['driverLicenceSeized'] is False
    assert prohibition['originalCauseCd'] == 'IRP90FAIL'
    assert prohibition['prohibitionNoticeNo'] == '21900123'


def test_missing_required_data_fails_mapping(data):
    session, event, user, agency = data
    event['confirmation_of_service_date'] = None
    with pytest.raises(VipsMappingError, match='service date'):
        actions_vips_irp.build_payload(session, event, {
            'irp_number': '219001234', 'driver_licence_seized': 'YES', 'irp_prohibition_type': 'BACFAIL',
        }, user, agency)
    with pytest.raises(VipsMappingError, match='impoundment reason'):
        actions_vips_vi.build_payload(session, event, {}, user, agency)


@pytest.mark.parametrize('notice_number', ['12345678', '1234567890', '12AB56789', ' 09001234'])
@pytest.mark.parametrize('form_type', ['vi', 'irp'])
def test_notice_numbers_must_be_nine_digits(data, notice_number, form_type):
    session, event, user, agency = data
    if form_type == 'vi':
        form = {
            'VI_number': notice_number, 'date_of_impound': datetime(2026, 12, 9),
            'excessive_speed': True,
        }
        build = actions_vips_vi.build_payload
    else:
        form = {
            'irp_number': notice_number, 'driver_licence_seized': 'YES',
            'irp_prohibition_type': 'BACFAIL',
        }
        build = actions_vips_irp.build_payload
    with pytest.raises(VipsMappingError, match='exactly 9 digits'):
        build(session, event, form, user, agency)


def test_missing_required_cross_references_fail(data):
    session, event, user, agency = data
    with pytest.raises(VipsMappingError, match='agency'):
        actions_vips_irp.build_payload(session, event, {
            'irp_number': '219001234', 'driver_licence_seized': 'YES', 'irp_prohibition_type': 'BACFAIL',
        }, user, {'id': 999})
    with pytest.raises(VipsMappingError, match='IRP cause'):
        actions_vips_irp.build_payload(session, event, {
            'irp_number': '219001234', 'driver_licence_seized': 'YES', 'irp_prohibition_type': 'UNKNOWN',
        }, user, agency)
    with pytest.raises(VipsMappingError, match='impound reason'):
        actions_vips_vi.build_payload(session, event, {
            'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
            'street_racing': True,
        }, user, agency)


@pytest.mark.parametrize('form_type', ['vi', 'irp'])
def test_missing_optional_cross_references_are_omitted(data, form_type, caplog):
    references, event, user, agency = data
    session = Mock()
    session.get.side_effect = references.get
    session.query.return_value.filter.return_value.first.return_value = None
    event.update(driver_jurisdiction='unknown', driver_prov='unknown', offence_city='unknown',
                 impound_lot_operator=999, vehicle_jurisdiction='unknown',
                 vehicle_style='unknown', vehicle_mk_md='unknown')
    if form_type == 'vi':
        result = actions_vips_vi.build_payload(session, event, {
            'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
            'excessive_speed': True,
        }, user, agency)
        assert 'dlJurisdictionCd' not in result['impoundment']
        assert 'impoundLotOperatorId' not in result['impoundment']
        assert 'seizureLocationTxt' not in result['impoundment']
        assert 'lpJurisdictionCd' not in result['vehicle']
        assert 'vehicleStyleTxt' not in result['vehicle']
        assert 'vehicleMakeTxt' not in result['vehicle']
        driver = result['registrations'][0]
    else:
        result = actions_vips_irp.build_payload(session, event, {
            'irp_number': '219001234', 'driver_licence_seized': 'YES', 'irp_prohibition_type': 'BACFAIL',
        }, user, agency)
        assert 'cityNm' not in result['prohibition']
        driver = result['registration']
    assert 'licence' not in driver
    assert 'provinceCd' not in driver['addresses'][0]
    assert 'countryNm' not in driver['addresses'][0]
    assert 'No optional' in caplog.text


def test_empty_optional_reference_values_are_omitted(data):
    references, event, user, agency = data
    session = Mock()

    def get(model, key):
        if model == JurisdictionCrossRef:
            return SimpleNamespace(vips_jurisdictions_objectCd=None)
        if model == IloIdCrossRef:
            return SimpleNamespace(vips_impound_lot_operator_id=None)
        return references.get(model, key)

    session.get.side_effect = get
    event['impound_lot_operator'] = 1
    result = actions_vips_vi.build_payload(session, event, {
        'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
        'excessive_speed': True,
    }, user, agency)
    assert 'impoundLotOperatorId' not in result['impoundment']
    assert 'dlJurisdictionCd' not in result['impoundment']
    assert 'licence' not in result['registrations'][0]


@pytest.mark.parametrize('status,success', [(201, True), (409, True), (400, False), (503, False)])
def test_api_accepts_created_and_duplicate_only(monkeypatch, status, success):
    config = actions_vips_common.Config
    for key in ('VIPS_API_ROOT_URL', 'VIPS_TOKEN_URL', 'VIPS_CLIENT_ID', 'VIPS_CLIENT_SECRET'):
        monkeypatch.setattr(config, key, 'test')
    token = Mock()
    token.json.return_value = {'access_token': 'token'}
    result = Mock(status_code=status)
    post = Mock(side_effect=[token, result])
    monkeypatch.setattr(actions_vips_common.requests, 'post', post)
    if success:
        actions_vips_common.post_vips('prohibitions', {'prohibition': {}}, 'correlation-123')
    else:
        with pytest.raises(requests.HTTPError):
            actions_vips_common.post_vips('prohibitions', {'prohibition': {}}, 'correlation-123')
    assert post.call_args.kwargs['headers']['Authorization'] == 'Bearer token'
    assert post.call_args.kwargs['headers']['X-Correlation-ID'] == 'correlation-123'


@pytest.mark.parametrize('form_type,status,body,expected', [
    ('vi', 201, {'impoundmentId': 456, 'prohibitionId': 789}, {'impoundmentId': 456}),
    ('irp', 201, {'impoundmentId': 456, 'prohibitionId': 789}, {'prohibitionId': 789}),
    ('irp', 201, {}, {}),
    ('irp', 409, {'prohibitionId': 789}, {}),
    ('vi', 409, {'impoundmentId': 456}, {}),
])
def test_created_response_id_in_splunk(monkeypatch, form_type, status, body, expected):
    config = actions_vips_common.Config
    for key in ('VIPS_API_ROOT_URL', 'VIPS_TOKEN_URL', 'VIPS_CLIENT_ID', 'VIPS_CLIENT_SECRET'):
        monkeypatch.setattr(config, key, 'test')
    token = Mock()
    token.json.return_value = {'access_token': 'token'}
    response = Mock(status_code=status)
    response.json.return_value = body
    monkeypatch.setattr(actions_vips_common.requests, 'post', Mock(side_effect=[token, response]))
    splunk_post = Mock()
    monkeypatch.setattr(actions_vips.splunk, '_post_to_splunk', splunk_post)

    success, args = actions_vips.send_api_payload(
        event_type=form_type, message={'event_id': 1}, vips_api_payload={},
        config=SimpleNamespace(OPENSHIFT_PLATE='test'))
    assert success
    assert args['vips_notice_exists'] is (status == 409)
    actions_vips.splunk.log_to_splunk(**args)
    event = splunk_post.call_args.args[0]['event']
    assert {key: event[key] for key in ('impoundmentId', 'prohibitionId') if key in event} == expected
    assert event['request_id'] == args['request_id']
    if status == 409:
        response.json.assert_not_called()


def test_invalid_created_response_json_does_not_retry(monkeypatch, caplog):
    response = Mock(status_code=201)
    response.json.side_effect = ValueError('invalid JSON')
    monkeypatch.setattr(actions_vips, 'post_vips', Mock(return_value=response))
    success, args = actions_vips.send_api_payload(
        event_type='vi', message={'event_id': 1}, vips_api_payload={})
    assert success
    assert 'impoundmentId' not in args['splunk_data']
    assert 'invalid JSON' in caplog.text


@pytest.mark.parametrize('service', ['notice', 'document'])
def test_vips_http_failures_log_response_body(monkeypatch, caplog, service):
    response = Mock(text='VIPS rejected the submitted field')
    error = requests.HTTPError('VIPS request failed', response=response)
    if service == 'notice':
        monkeypatch.setattr(actions_vips, 'post_vips', Mock(side_effect=error))
        success, _ = actions_vips.send_api_payload(
            event_type='vi', message={'event_id': 1}, vips_api_payload={})
    else:
        monkeypatch.setattr(actions_vips, 'post_vips_document', Mock(side_effect=error))
        success, _ = actions_vips.send_api_document(
            event_type='vi', form_data={'VI_number': '009001234'}, file_data='JVBERi0=',
            message={'event_id': 1})
    assert not success
    assert 'VIPS rejected the submitted field' in caplog.text


@pytest.mark.parametrize('service', ['notice', 'document'])
def test_vips_transport_failures_without_response_do_not_log_response_body(monkeypatch, caplog, service):
    error = requests.Timeout('VIPS connection timed out')
    if service == 'notice':
        monkeypatch.setattr(actions_vips, 'post_vips', Mock(side_effect=error))
        success, _ = actions_vips.send_api_payload(
            event_type='vi', message={'event_id': 1}, vips_api_payload={})
    else:
        monkeypatch.setattr(actions_vips, 'post_vips_document', Mock(side_effect=error))
        success, _ = actions_vips.send_api_document(
            event_type='vi', form_data={'VI_number': '009001234'}, file_data='JVBERi0=',
            message={'event_id': 1})
    assert not success
    assert 'response body' not in caplog.text
    assert 'VIPS connection timed out' in caplog.text


def test_vips_api_pipeline_has_separate_destination():
    email_pipeline = actions_vips.send_to_vips_actions()
    api_pipeline = actions_vips.send_to_vips_api_actions()
    assert {step['event'] for step in email_pipeline} == {'VIPS'}
    assert {step['event'] for step in api_pipeline} == {'VIPS API'}
    assert any(step['try'] is actions_vips.send_api_payload for step in api_pipeline)
    for form_type in ('vi', 'irp'):
        pipeline = business.process_incoming_form()[form_type]
        email_index = next(i for i, step in enumerate(pipeline) if step.get('event') == 'VIPS')
        api_index = next(i for i, step in enumerate(pipeline) if step.get('event') == 'VIPS API')
        assert email_index < api_index


@pytest.mark.parametrize('search,make,model', [
    ('FERRARI - 512', 'FERRARI', '512'),
    ('FERRARI', 'FERRARI', None),
    (' - 512', None, '512'),
    ('FERRARI - 512 - SPECIAL', 'FERRARI', '512 - SPECIAL'),
    (None, None, None),
    ('   ', None, None),
    (' - ', None, None),
])
def test_vi_resolves_city_code_and_vehicle_make_model(data, search, make, model):
    _, event, user, agency = data
    engine = sa.create_engine('sqlite://')
    for table_model in (AgencyCrossref, City, Vehicle, VehicleColour, ImpoundReasonCodes, JurisdictionCrossRef, ProvinceCrossRef):
        table_model.__table__.create(engine)
    with Session(engine) as session:
        session.add_all([
            AgencyCrossref(agency_id=1, agency_name='Agency', vips_policedetachments_agency_id='123'),
            City(id=1, objectCd='VCTA', objectDsc='VICTORIA'),
            Vehicle(id=1, mk='FORD', md='MUST', search=search),
            VehicleColour(code='BLK', display_name='BLACK'),
            VehicleColour(code='BLU', display_name='BLUE'),
            ImpoundReasonCodes(df_unique_code='EXSPEED', vips_value_cd='EXSPEED'),
            JurisdictionCrossRef(jurisdiction_code='CA_BC', vips_jurisdictions_objectCd='BC'),
            ProvinceCrossRef(province_code='CA_BC', vips_province_code='BC', vips_country_code='CAN'),
        ])
        session.flush()
        event.update(offence_city='VCTA', vehicle_mk_md='FORD-MUST', vehicle_colour='{BLK,BLU}')
        result = actions_vips_vi.build_payload(session, event, {
            'VI_number': '009001234', 'date_of_impound': datetime(2026, 12, 9),
            'excessive_speed': True, 'driver_is_regist_owner': 'YES',
        }, user, agency)
        assert result['impoundment']['seizureLocationTxt'] == 'VICTORIA'
        assert result['vehicle'].get('vehicleMakeTxt') == make
        assert result['vehicle'].get('vehicleModelTxt') == model
        assert result['vehicle']['vehicleColourTxt'] == 'BLACK, BLUE'


@pytest.mark.parametrize('api_status, expected_posts, expected_status',
                         [('pending', 1, 'sent'), ('sent', 0, 'sent')])
@pytest.mark.parametrize('event_type,number_key,id_field', [
    ('vi', 'VI_number', 'impoundmentId'),
    ('irp', 'irp_number', 'prohibitionId'),
])
def test_pipeline_sends_api_once_and_keeps_email_separate(
        monkeypatch, api_status, expected_posts, expected_status, event_type, number_key, id_field):
    session = Mock()
    session.query.return_value.filter.return_value.one.return_value = SimpleNamespace(
        submission_event_id=10, status='sent', vi_sent_status='retrying')
    api_event = SimpleNamespace(submission_event_id=11, status=api_status)
    session.query.return_value.filter_by.return_value.one_or_none.return_value = api_event
    app = Mock()
    app.app_context.return_value = nullcontext()
    db = SimpleNamespace(session=session)
    posted = Mock(return_value=Mock(status_code=201, json=Mock(return_value={id_field: 7})))
    monkeypatch.setattr(actions_vips, 'post_vips', posted)
    document = Mock(return_value=Mock(status_code=201, json=Mock(return_value={'documentId': 8})))
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    document_list = Mock()
    monkeypatch.setattr(actions_vips, 'get_vips_documents', document_list)
    monkeypatch.setattr(actions_vips_vi, 'build_payload', Mock(return_value={'impoundment': {}}))
    monkeypatch.setattr(actions_vips_irp, 'build_payload', Mock(return_value={'prohibition': {}}))
    splunk_post = Mock()
    monkeypatch.setattr(actions_vips.splunk, '_post_to_splunk', splunk_post)
    changed = []
    monkeypatch.setattr(actions_vips.actions, '_update_submission_event_status',
                        lambda _db, event_id, status: changed.append((event_id, status)))

    middle_logic(actions_vips.send_to_vips_actions() + actions_vips.send_to_vips_api_actions(),
                 app=app, db=db, event_type=event_type,
                 config=SimpleNamespace(OPENSHIFT_PLATE='test'),
                 storage_ref={'form_ref_id': 3}, message={'event_id': 1},
                 event_data={}, form_data={number_key: '009001234' if event_type == 'vi' else '219001234'},
                 file_data='JVBERi0=',
                 user_data={}, agency_data={})
    assert posted.call_count == expected_posts
    assert document.call_count == expected_posts
    document_list.assert_not_called()
    if expected_posts:
        assert changed == [(11, 'processing'), (11, expected_status)]
        if event_type == 'vi':
            assert session.query.return_value.filter.return_value.one.return_value.vi_sent_status == 'sent'
        correlation_id = posted.call_args.args[2]
        assert str(UUID(correlation_id)) == correlation_id
        notice_event = splunk_post.call_args_list[0].args[0]['event']
        document_event = splunk_post.call_args_list[1].args[0]['event']
        assert notice_event['request_id'] == correlation_id
        assert notice_event[id_field] == 7
        assert document_event['request_id'] == document.call_args.args[3]
        assert document_event['documentId'] == 8
    else:
        assert not changed


@pytest.mark.parametrize('event_type', ['vi', 'irp'])
def test_pipeline_retries_timed_out_write(monkeypatch, event_type):
    session = Mock()
    session.query.return_value.filter.return_value.one.return_value = SimpleNamespace(
        submission_event_id=10, status='sent')
    session.query.return_value.filter_by.return_value.one_or_none.return_value = SimpleNamespace(
        submission_event_id=11, status='pending')
    app = Mock()
    app.app_context.return_value = nullcontext()
    db = SimpleNamespace(session=session)
    monkeypatch.setattr(actions_vips_vi, 'build_payload', Mock(return_value={'impoundment': {}}))
    monkeypatch.setattr(actions_vips_irp, 'build_payload', Mock(return_value={'prohibition': {}}))
    posted = Mock(side_effect=requests.Timeout('notice timed out'))
    monkeypatch.setattr(actions_vips, 'post_vips', posted)
    document = Mock()
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    retry = Mock(side_effect=lambda **args: (True, args))
    retry.__name__ = 'add_to_retry_queue'
    monkeypatch.setattr(actions_vips.actions, 'add_to_retry_queue', retry)
    record = Mock(side_effect=lambda **args: (True, args))
    record.__name__ = 'record_event_error'
    monkeypatch.setattr(actions_vips.actions, 'record_event_error', record)
    splunk_post = Mock()
    monkeypatch.setattr(actions_vips.splunk, '_post_to_splunk', splunk_post)
    changed = []
    monkeypatch.setattr(actions_vips.actions, '_update_submission_event_status',
                        lambda _db, event_id, status: changed.append((event_id, status)))

    middle_logic(actions_vips.send_to_vips_actions() + actions_vips.send_to_vips_api_actions(),
                 app=app, db=db, event_type=event_type,
                 config=SimpleNamespace(OPENSHIFT_PLATE='test'),
                 storage_ref={'form_ref_id': 3}, message={'event_id': 1, 'event_type': event_type},
                 event_data={}, form_data={}, user_data={}, agency_data={})
    assert retry.call_count == 1
    assert changed == [(11, 'processing'), (11, 'retrying')]
    request_id = splunk_post.call_args.args[0]['event']['request_id']
    assert str(UUID(request_id)) == request_id
    assert posted.call_args.args[2] == request_id
    document.assert_not_called()
    assert record.call_count == 2
    error = record.call_args_list[0].kwargs['error']
    assert error['error_code'] == ErrorCode.E12
    assert error['event_id'] == 1 and error['event_type'] == event_type
    assert error['func'] is actions_vips.send_api_payload
    assert 'notice timed out' in error['error_details'] and request_id in error['error_details']
    assert record.call_args_list[1].kwargs['error']['error_code'] == ErrorCode.E06
    if event_type == 'vi':
        assert session.query.return_value.filter.return_value.one.return_value.vi_sent_status == 'retrying'


@pytest.mark.parametrize('event_type,builder', [('vi', actions_vips_vi), ('irp', actions_vips_irp)])
@pytest.mark.parametrize('exc,code', [
    (VipsMappingError('missing mapping'), ErrorCode.E11),
    (sa.exc.SQLAlchemyError('database unavailable'), ErrorCode.E12),
])
def test_pipeline_records_payload_preparation_failures(monkeypatch, event_type, builder, exc, code):
    session = Mock()
    session.query.return_value.filter_by.return_value.one_or_none.return_value = SimpleNamespace(
        submission_event_id=11, status='pending')
    app = Mock()
    app.app_context.return_value = nullcontext()
    monkeypatch.setattr(builder, 'build_payload', Mock(side_effect=exc))
    record = Mock(side_effect=lambda **args: (True, args))
    record.__name__ = 'record_event_error'
    monkeypatch.setattr(actions_vips.actions, 'record_event_error', record)
    queue = Mock(side_effect=lambda **args: (True, args))
    queue.__name__ = 'add_to_persistent_failed_queue'
    monkeypatch.setattr(actions_vips.actions, 'add_to_persistent_failed_queue', queue)
    posted = Mock()
    monkeypatch.setattr(actions_vips, 'post_vips', posted)
    changed = []
    monkeypatch.setattr(actions_vips.actions, '_update_submission_event_status',
                        lambda _db, event_id, status: changed.append((event_id, status)))

    middle_logic(actions_vips.send_to_vips_api_actions(), app=app, db=SimpleNamespace(session=session),
                 event_type=event_type, storage_ref={'form_ref_id': 3},
                 message={'event_id': 1, 'event_type': event_type},
                 event_data={}, form_data={}, user_data={}, agency_data={})

    assert record.call_count == queue.call_count == 1
    error = record.call_args.kwargs['error']
    assert error['error_code'] == code
    assert error['event_id'] == 1 and error['event_type'] == event_type
    assert error['func'] is actions_vips.prepare_api_payload
    assert str(exc) in error['error_details']
    assert changed == [(11, 'processing'), (11, 'error')]
    posted.assert_not_called()


@pytest.mark.parametrize('form_type,number_key,number,endpoint,document_type', [
    ('vi', 'VI_number', '009001234', 'impoundments/00900123/documents', 'MV2721'),
    ('irp', 'irp_number', '219001234', 'prohibitions/21900123/documents', 'MV2723'),
])
def test_upload_document_uses_multipart_and_full_notice_number(
        monkeypatch, form_type, number_key, number, endpoint, document_type):
    config = actions_vips_common.Config
    for key in ('VIPS_API_ROOT_URL', 'VIPS_TOKEN_URL', 'VIPS_CLIENT_ID', 'VIPS_CLIENT_SECRET'):
        monkeypatch.setattr(config, key, 'https://test')
    token = Mock()
    token.json.return_value = {'access_token': 'token'}
    response = Mock(status_code=201)
    response.json.return_value = {'documentId': 123}
    post = Mock(side_effect=[token, response])
    monkeypatch.setattr(actions_vips_common.requests, 'post', post)
    success, args = actions_vips.send_api_document(
        event_type=form_type, form_data={number_key: number}, file_data='JVBERi0xLjQ=',
        message={'event_id': 1})
    assert success
    assert post.call_args.args[0] == f'https://test/{endpoint}'
    assert post.call_args.kwargs['data'] == {'documentTypeCd': document_type}
    assert post.call_args.kwargs['files'] == {'file': ('notice.pdf', b'%PDF-1.4', 'application/pdf')}
    assert post.call_args.kwargs['headers']['X-Correlation-ID'] == args['request_id']
    assert post.call_args.kwargs['headers']['Authorization'] == 'Bearer token'
    assert args['splunk_data']['documentId'] == 123


@pytest.mark.parametrize('notice_status', [201, 409])
@pytest.mark.parametrize('event_type,number_key', [('vi', 'VI_number'), ('irp', 'irp_number')])
def test_pipeline_retries_failed_document_after_successful_notice(monkeypatch, notice_status, event_type, number_key):
    session = Mock()
    session.query.return_value.filter_by.return_value.one_or_none.return_value = SimpleNamespace(
        submission_event_id=11, status='pending')
    app = Mock()
    app.app_context.return_value = nullcontext()
    db = SimpleNamespace(session=session)
    monkeypatch.setattr(actions_vips_vi, 'build_payload', Mock(return_value={'impoundment': {}}))
    monkeypatch.setattr(actions_vips_irp, 'build_payload', Mock(return_value={'prohibition': {}}))
    notice = Mock(return_value=Mock(status_code=notice_status, json=Mock(return_value={})))
    monkeypatch.setattr(actions_vips, 'post_vips', notice)
    document = Mock(side_effect=requests.Timeout('document timed out'))
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    document_list = Mock(return_value=[])
    monkeypatch.setattr(actions_vips, 'get_vips_documents', document_list)
    retry = Mock(side_effect=lambda **args: (True, args))
    retry.__name__ = 'add_to_retry_queue'
    monkeypatch.setattr(actions_vips.actions, 'add_to_retry_queue', retry)
    record = Mock(side_effect=lambda **args: (True, args))
    record.__name__ = 'record_event_error'
    monkeypatch.setattr(actions_vips.actions, 'record_event_error', record)
    monkeypatch.setattr(actions_vips.splunk, '_post_to_splunk', Mock())
    changed = []
    monkeypatch.setattr(actions_vips.actions, '_update_submission_event_status',
                        lambda _db, event_id, status: changed.append((event_id, status)))

    middle_logic(actions_vips.send_to_vips_api_actions(), app=app, db=db, event_type=event_type,
                 config=SimpleNamespace(OPENSHIFT_PLATE='test'), storage_ref={'form_ref_id': 3},
                 message={'event_id': 1, 'event_type': event_type}, event_data={},
                 form_data={number_key: '009001234' if event_type == 'vi' else '219001234'},
                 file_data='JVBERi0=', user_data={}, agency_data={})
    assert notice.call_count == document.call_count == retry.call_count == 1
    assert document_list.call_count == (notice_status == 409)
    assert changed == [(11, 'processing'), (11, 'retrying')]
    assert record.call_count == 2
    error = record.call_args_list[0].kwargs['error']
    assert error['error_code'] == ErrorCode.E12
    assert error['event_id'] == 1 and error['event_type'] == event_type
    assert error['func'] is actions_vips.send_api_document
    assert 'document timed out' in error['error_details']
    assert document.call_args.args[3] in error['error_details']
    assert record.call_args_list[1].kwargs['error']['error_code'] == ErrorCode.E06
    if event_type == 'vi':
        assert session.query.return_value.filter.return_value.one.return_value.vi_sent_status == 'retrying'


@pytest.mark.parametrize('event_type,number_key,number,endpoint,document_type', [
    ('vi', 'VI_number', '009001234', 'impoundments/00900123/documents', 'MV2721'),
    ('irp', 'irp_number', '219001234', 'prohibitions/21900123/documents', 'MV2723'),
])
@pytest.mark.parametrize('existing', [True, False])
def test_existing_notice_checks_documents_before_upload(
        monkeypatch, event_type, number_key, number, endpoint, document_type, existing):
    session = Mock()
    session.query.return_value.filter_by.return_value.one_or_none.return_value = SimpleNamespace(
        submission_event_id=11, status='pending')
    session.query.return_value.filter.return_value.one.return_value = SimpleNamespace(vi_sent_status='sent')
    app = Mock()
    app.app_context.return_value = nullcontext()
    builder = actions_vips_vi if event_type == 'vi' else actions_vips_irp
    monkeypatch.setattr(builder, 'build_payload', Mock(return_value={}))
    monkeypatch.setattr(actions_vips, 'post_vips', Mock(return_value=Mock(status_code=409)))
    docs = [{'documentTypeCd': 'OTHER', 'documentId': 10}]
    if existing:
        docs.append({'documentTypeCd': document_type, 'documentId': 42})
    document_list = Mock(return_value=docs)
    monkeypatch.setattr(actions_vips, 'get_vips_documents', document_list)
    document = Mock(return_value=Mock(status_code=201, json=Mock(return_value={'documentId': 43})))
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    splunk_post = Mock()
    monkeypatch.setattr(actions_vips.splunk, '_post_to_splunk', splunk_post)
    changed = []
    monkeypatch.setattr(actions_vips.actions, '_update_submission_event_status',
                        lambda _db, event_id, status: changed.append((event_id, status)))

    middle_logic(actions_vips.send_to_vips_api_actions(), app=app, db=SimpleNamespace(session=session),
                 event_type=event_type, config=SimpleNamespace(OPENSHIFT_PLATE='test'),
                 storage_ref={'form_ref_id': 3}, message={'event_id': 1, 'event_type': event_type},
                 event_data={}, form_data={number_key: number}, file_data=None if existing else 'JVBERi0=',
                 user_data={}, agency_data={})
    assert changed == [(11, 'processing'), (11, 'sent')]
    assert document_list.call_args.args[0] == endpoint
    request_id = document_list.call_args.args[1]
    assert str(UUID(request_id)) == request_id
    events = [call.args[0]['event'] for call in splunk_post.call_args_list]
    lookup_event = events[1]
    assert lookup_event['request_id'] == request_id
    if existing:
        document.assert_not_called()
        assert lookup_event['event'] == 'VIPS document already exists'
        assert lookup_event['documentId'] == 42
    else:
        assert lookup_event['event'] == 'VIPS document not found'
        assert document.call_count == 1
        assert document.call_args.args[0] == endpoint
        assert document.call_args.args[2] == document_type
        assert document.call_args.args[3] != request_id


@pytest.mark.parametrize('event_type,number_key', [('vi', 'VI_number'), ('irp', 'irp_number')])
def test_failed_document_list_retries_without_upload(monkeypatch, event_type, number_key):
    session = Mock()
    session.query.return_value.filter_by.return_value.one_or_none.return_value = SimpleNamespace(
        submission_event_id=11, status='pending')
    app = Mock()
    app.app_context.return_value = nullcontext()
    builder = actions_vips_vi if event_type == 'vi' else actions_vips_irp
    monkeypatch.setattr(builder, 'build_payload', Mock(return_value={}))
    monkeypatch.setattr(actions_vips, 'post_vips', Mock(return_value=Mock(status_code=409)))
    listing = Mock(side_effect=requests.Timeout('list timed out'))
    monkeypatch.setattr(actions_vips, 'get_vips_documents', listing)
    document = Mock()
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    retry = Mock(side_effect=lambda **args: (True, args))
    retry.__name__ = 'add_to_retry_queue'
    monkeypatch.setattr(actions_vips.actions, 'add_to_retry_queue', retry)
    record = Mock(side_effect=lambda **args: (True, args))
    record.__name__ = 'record_event_error'
    monkeypatch.setattr(actions_vips.actions, 'record_event_error', record)
    splunk_post = Mock()
    monkeypatch.setattr(actions_vips.splunk, '_post_to_splunk', splunk_post)
    changed = []
    monkeypatch.setattr(actions_vips.actions, '_update_submission_event_status',
                        lambda _db, event_id, status: changed.append((event_id, status)))

    middle_logic(actions_vips.send_to_vips_api_actions(), app=app, db=SimpleNamespace(session=session),
                 event_type=event_type, config=SimpleNamespace(OPENSHIFT_PLATE='test'),
                 storage_ref={'form_ref_id': 3}, message={'event_id': 1, 'event_type': event_type},
                 event_data={}, form_data={number_key: '009001234'}, file_data='JVBERi0=',
                 user_data={}, agency_data={})
    document.assert_not_called()
    assert retry.call_count == 1
    assert changed == [(11, 'processing'), (11, 'retrying')]
    error = record.call_args_list[0].kwargs['error']
    assert error['error_code'] == ErrorCode.E12
    assert error['func'] is actions_vips.check_api_documents
    assert listing.call_args.args[1] in error['error_details']
    assert splunk_post.call_args.args[0]['event']['request_id'] == listing.call_args.args[1]


@pytest.mark.parametrize('body', [{}, [None], [{'documentTypeCd': 42}]])
def test_document_list_rejects_malformed_response(monkeypatch, body):
    monkeypatch.setattr(actions_vips_common, 'vips_auth_header', Mock(return_value={'Authorization': 'Bearer token'}))
    response = Mock(status_code=200, json=Mock(return_value=body))
    monkeypatch.setattr(actions_vips_common.requests, 'get', Mock(return_value=response))
    monkeypatch.setattr(actions_vips_common.Config, 'VIPS_API_ROOT_URL', 'https://test')
    with pytest.raises(ValueError, match='Invalid VIPS document list response'):
        actions_vips_common.get_vips_documents('impoundments/00900123/documents', 'correlation')


def test_document_list_rejects_invalid_json(monkeypatch):
    monkeypatch.setattr(actions_vips_common, 'vips_auth_header', Mock(return_value={}))
    monkeypatch.setattr(actions_vips_common.Config, 'VIPS_API_ROOT_URL', 'https://test')
    response = Mock(status_code=200)
    response.json.side_effect = ValueError('invalid JSON')
    monkeypatch.setattr(actions_vips_common.requests, 'get', Mock(return_value=response))
    with pytest.raises(ValueError, match='invalid JSON'):
        actions_vips_common.get_vips_documents('impoundments/00900123/documents', 'correlation')


def test_document_list_uses_authentication_and_correlation(monkeypatch):
    config = actions_vips_common.Config
    for key in ('VIPS_API_ROOT_URL', 'VIPS_TOKEN_URL', 'VIPS_CLIENT_ID', 'VIPS_CLIENT_SECRET'):
        monkeypatch.setattr(config, key, 'https://test')
    token = Mock()
    token.json.return_value = {'access_token': 'token'}
    monkeypatch.setattr(actions_vips_common.requests, 'post', Mock(return_value=token))
    get = Mock(return_value=Mock(status_code=200, json=Mock(return_value=[])))
    monkeypatch.setattr(actions_vips_common.requests, 'get', get)
    assert actions_vips_common.get_vips_documents('impoundments/00900123/documents', 'correlation') == []
    assert get.call_args.args[0] == 'https://test/impoundments/00900123/documents'
    assert get.call_args.kwargs['headers'] == {
        'Authorization': 'Bearer token', 'X-Correlation-ID': 'correlation'}
    assert get.call_args.kwargs['timeout'] == 60


def test_document_list_http_error_retains_response(monkeypatch):
    monkeypatch.setattr(actions_vips_common, 'vips_auth_header', Mock(return_value={}))
    monkeypatch.setattr(actions_vips_common.Config, 'VIPS_API_ROOT_URL', 'https://test')
    response = Mock(status_code=503, text='VIPS unavailable')
    monkeypatch.setattr(actions_vips_common.requests, 'get', Mock(return_value=response))
    with pytest.raises(requests.HTTPError) as error:
        actions_vips_common.get_vips_documents('prohibitions/21900123/documents', 'correlation')
    assert error.value.response is response


@pytest.mark.parametrize('file_data', [
    None, '', 'invalid!', base64.b64encode(b'a' * (3 * 1024 * 1024 + 1)).decode(),
])
def test_invalid_document_data_is_not_uploaded(monkeypatch, file_data):
    document = Mock()
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    success, args = actions_vips.send_api_document(
        event_type='irp', form_data={'irp_number': '219001234'}, file_data=file_data,
        message={'event_id': 1})
    assert not success
    document.assert_not_called()
    assert args['error']['error_code'] == ErrorCode.E11
    assert args['splunk_data']['event'] == 'VIPS document upload failed'


def test_document_authentication_error_uses_api_error_code(monkeypatch):
    monkeypatch.setattr(actions_vips, 'post_vips_document',
                        Mock(side_effect=VipsMappingError('VIPS credentials missing')))
    success, args = actions_vips.send_api_document(
        event_type='irp', form_data={'irp_number': '219001234'}, file_data='JVBERi0=',
        message={'event_id': 1})
    assert not success
    assert args['error']['error_code'] == ErrorCode.E12


def test_document_upload_rejects_invalid_notice_number(monkeypatch):
    document = Mock()
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    success, args = actions_vips.send_api_document(
        event_type='vi', form_data={'VI_number': '1234567'}, file_data='JVBERi0=',
        message={'event_id': 1})
    assert not success
    assert args['error']['error_code'] == ErrorCode.E11
    document.assert_not_called()


def test_malformed_document_response_does_not_repeat_successful_upload(monkeypatch):
    response = Mock(status_code=201)
    response.json.side_effect = ValueError('invalid JSON')
    document = Mock(return_value=response)
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    success, args = actions_vips.send_api_document(
        event_type='irp', form_data={'irp_number': '219001234'}, file_data='JVBERi0=',
        message={'event_id': 1})
    assert success
    assert document.call_count == 1
    assert args['splunk_data']['event'] == 'VIPS document uploaded'
    assert 'documentId' not in args['splunk_data']


def test_document_accepts_maximum_size(monkeypatch):
    document = Mock(return_value=Mock(json=Mock(return_value={})))
    monkeypatch.setattr(actions_vips, 'post_vips_document', document)
    pdf = b'a' * (3 * 1024 * 1024)
    success, _ = actions_vips.send_api_document(
        event_type='vi', form_data={'VI_number': '009001234'},
        file_data=base64.b64encode(pdf).decode(), message={'event_id': 1})
    assert success
    assert document.call_args.args[1] == pdf


def test_document_conflict_is_not_treated_as_success(monkeypatch):
    config = actions_vips_common.Config
    for key in ('VIPS_API_ROOT_URL', 'VIPS_TOKEN_URL', 'VIPS_CLIENT_ID', 'VIPS_CLIENT_SECRET'):
        monkeypatch.setattr(config, key, 'https://test')
    token = Mock()
    token.json.return_value = {'access_token': 'token'}
    monkeypatch.setattr(actions_vips_common.requests, 'post', Mock(side_effect=[token, Mock(status_code=409)]))
    with pytest.raises(requests.HTTPError):
        actions_vips_common.post_vips_document('prohibitions/1/documents', b'%PDF', 'MV2723', 'id')
