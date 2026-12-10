import json

import pytest
import sqlalchemy as sa

from python.scripts import sync_ilo_cross_ref as sync_script


def vips(identity_id, business, legal=None, address='1 MAIN ST', city='VICTORIA', phones=(), fax=()):
    return {
        'identityId': identity_id, 'businessNm': business, 'legalNm': legal or business,
        'addressFirstLineTxt': address, 'addressSecondLineTxt': None, 'addressThirdLineTxt': None,
        'cityNm': city, 'provinceCd': 'BC', 'postalCodeTxt': 'V8V8V8',
        'phoneNumbers': list(phones), 'faxNumbers': list(fax),
    }


@pytest.fixture
def conn():
    engine = sa.create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE impound_lot_operator (id INTEGER PRIMARY KEY AUTOINCREMENT, name, name_print, '
            'lot_address, city, phone)'))
        connection.execute(sa.text(
            'CREATE TABLE ilo_cross_ref (impound_lot_operator_id INTEGER PRIMARY KEY, '
            'vips_impound_lot_operator_id INTEGER, vips_legal_name, vips_business_name, '
            'vips_address_first_line, vips_address_second_line, vips_address_third_line, vips_city, '
            'vips_province_code, vips_postal_code, vips_phone_numbers, vips_fax_numbers)'))
        yield connection


def add_local(conn, name, address='', city='', phone=''):
    return conn.execute(sa.text(
        'INSERT INTO impound_lot_operator (name, name_print, lot_address, city, phone) '
        'VALUES (:n, :n, :a, :c, :p) RETURNING id'), {'n': name, 'a': address, 'c': city, 'p': phone}).scalar()


def operators(*items):
    return [sync_script.VipsOperator.from_api(item) for item in items]


def test_flexible_name_match_with_address_confirmation(conn):
    local_id = add_local(conn, 'ARROWSMITH TOWING', '20 HILLIERS RD', 'QUALICUM BEACH')
    add_local(conn, 'AURORA TOWING', '2206 NADINA AVE N', 'HOUSTON')
    report = sync_script.sync(conn, operators(
        vips(186, 'Arrowsmith Auto & Towing', address='20 Hilliers Road', city='Qualicum Beach')))

    assert len(report['matched']) == 1 and report['created'] == []
    row = conn.execute(sa.text('SELECT * FROM ilo_cross_ref')).one()
    assert (row.impound_lot_operator_id, row.vips_impound_lot_operator_id) == (local_id, 186)
    assert conn.execute(sa.text('SELECT name FROM impound_lot_operator WHERE id = :i'),
                        {'i': local_id}).scalar() == 'ARROWSMITH AUTO & TOWING'


def test_phone_confirms_a_looser_name(conn):
    local_id = add_local(conn, 'MID ISLAND TOWING', '', '', '250-555-1234')
    sync_script.sync(conn, operators(
        vips(296, 'Mid Island Towing and Transport Ltd.', phones=['2505551234'], address='5 OTHER RD')))

    assert conn.execute(sa.text('SELECT impound_lot_operator_id FROM ilo_cross_ref')).scalar() == local_id


def test_similar_names_without_confirmation_are_not_matched(conn):
    add_local(conn, 'A1 TOWING', '1 A ST', 'HOPE')
    report = sync_script.sync(conn, operators(vips(7, 'A2 Towing', address='9 B ST', city='Victoria')))

    assert report['matched'] == [] and len(report['created']) == 1


def test_creates_missing_operators_in_upper_case_and_uppercases_existing(conn):
    add_local(conn, 'mixed Case Towing', '1 low st', 'hope', '250-000-0000')
    sync_script.sync(conn, operators(vips(9, "Wayne's Towing", address='2 Elm St', city='Hope', phones=['6045551212'])))

    rows = conn.execute(sa.text('SELECT name, name_print, lot_address, city, phone FROM impound_lot_operator')).all()
    assert len(rows) == 2
    assert all(value == value.upper() for row in rows for value in row)
    assert ("WAYNE'S TOWING", "WAYNE'S TOWING", '2 ELM ST', 'HOPE', '604-555-1212') in [tuple(r) for r in rows]


def test_existing_mapping_is_refreshed_and_rerun_is_idempotent(conn):
    local_id = add_local(conn, 'COMPLETELY DIFFERENT', '', '')
    conn.execute(sa.text('INSERT INTO ilo_cross_ref (impound_lot_operator_id, vips_impound_lot_operator_id) '
                         'VALUES (:i, 5)'), {'i': local_id})
    data = operators(vips(5, 'Renamed Towing', phones=['2505550000']))

    sync_script.sync(conn, data)
    second = sync_script.sync(conn, data)

    assert second['created'] == [] and second['matched'] == []
    assert conn.execute(sa.text('SELECT count(*) FROM impound_lot_operator')).scalar() == 1
    row = conn.execute(sa.text('SELECT vips_business_name, vips_phone_numbers FROM ilo_cross_ref')).one()
    assert row.vips_business_name == 'Renamed Towing' and json.loads(row.vips_phone_numbers) == ['2505550000']


def test_ambiguous_candidates_are_reported_not_mapped(conn):
    add_local(conn, 'PAYLESS TOWING (PEMBERTON)', city='SQUAMISH')
    add_local(conn, 'PAYLESS TOWING (SQUAMISH)', city='SQUAMISH')
    report = sync_script.sync(conn, operators(vips(1, 'Payless Towing', city='Squamish')))

    assert len(report['ambiguous']) == 1
    assert conn.execute(sa.text('SELECT count(*) FROM ilo_cross_ref')).scalar() == 0
    assert report['created'] == []


def test_csv_rows_cover_every_status(conn):
    add_local(conn, 'ARROWSMITH TOWING', '20 HILLIERS RD', 'QUALICUM BEACH')
    add_local(conn, 'UNRELATED GARAGE')
    mapped = add_local(conn, 'OLD NAME')
    conn.execute(sa.text('INSERT INTO ilo_cross_ref (impound_lot_operator_id, vips_impound_lot_operator_id) '
                         'VALUES (:i, 5)'), {'i': mapped})
    stale = add_local(conn, 'STALE ONE')
    conn.execute(sa.text('INSERT INTO ilo_cross_ref (impound_lot_operator_id, vips_impound_lot_operator_id) '
                         'VALUES (:i, 999)'), {'i': stale})
    report = sync_script.sync(conn, operators(
        vips(186, 'Arrowsmith Auto & Towing', address='20 Hilliers Road', city='Qualicum Beach'),
        vips(5, 'Renamed Towing'),
        vips(77, 'Brand New Lot', address='3 Elm St', city='Hope', phones=['6045551212'])))

    by_status = {r['status']: r for r in report['csv_rows']}
    assert sorted(by_status) == ['new mapping', 'new operator', 'no match', 'stale', 'updated']
    assert by_status['new mapping']['local_name'] == 'ARROWSMITH TOWING'
    assert by_status['new mapping']['vips_business_name'] == 'Arrowsmith Auto & Towing'
    assert by_status['new operator']['vips_phone'] == '6045551212' and 'local_id' not in by_status['new operator']
    assert by_status['no match']['local_name'] == 'UNRELATED GARAGE'
    assert list(sync_script.ILO_CSV_COLUMNS)[:2] == ['status', 'note']
