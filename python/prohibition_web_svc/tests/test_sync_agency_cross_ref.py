import csv

import pytest
import sqlalchemy as sa

from python.scripts import sync_agency_cross_ref as script


@pytest.fixture
def conn():
    with sa.create_engine('sqlite://').begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE agency_cross_refs (agency_id INTEGER PRIMARY KEY, agency_name, agency_city, '
            'icbc_detachment_name, icbc_city_name, vips_policedetachments_agency_id, '
            'vips_policedetachments_agency_nm)'))
        yield connection


def add(conn, agency_id, name, city='', icbc='', vips_id=None, vips_name=None):
    conn.execute(sa.text(
        'INSERT INTO agency_cross_refs VALUES (:i, :n, :c, :d, :c, :v, :vn)'),
        {'i': agency_id, 'n': name, 'c': city, 'd': icbc, 'v': vips_id, 'vn': vips_name})


def stored(conn, agency_id):
    return tuple(conn.execute(sa.text(
        'SELECT vips_policedetachments_agency_id, vips_policedetachments_agency_nm '
        'FROM agency_cross_refs WHERE agency_id = :i'), {'i': agency_id}).one())


def detachments(*pairs):
    return [script.Detachment(i, n) for i, n in pairs]


def test_existing_id_gets_current_vips_name(conn):
    add(conn, 1, 'Abbotsford Police Dept.', 'Abbotsford', vips_id='92', vips_name='Abbotsford')
    script.sync(conn, detachments((92, 'Abbotsford PD')))

    assert stored(conn, 1) == ('92', 'Abbotsford PD')


def test_renumbered_id_is_found_by_stored_name(conn):
    add(conn, 1, 'BCHP Burnaby', 'Burnaby', vips_id='261', vips_name='Port Mann Highway Patrol')
    report = script.sync(conn, detachments((300, 'Port Mann Highway Patrol'), (136, 'Burnaby')))

    assert stored(conn, 1) == ('300', 'Port Mann Highway Patrol')
    assert len(report['matched']) == 1


def test_unmapped_row_is_matched_by_name_and_city(conn):
    add(conn, 1, 'RCMP Port McNeill', 'Port McNeill')
    script.sync(conn, detachments((197, 'Port McNeil'), (195, 'Port Alice')))

    assert stored(conn, 1) == ('197', 'Port McNeil')


def test_municipal_and_provincial_duplicates_are_left_for_review(conn):
    add(conn, 1, 'Surrey Police Svc.', 'Surrey')
    report = script.sync(conn, detachments((157, 'Surrey (M)'), (162, 'Surrey (P)')))

    assert len(report['ambiguous']) == 1
    assert stored(conn, 1) == (None, None)


def test_gone_stored_name_is_only_suggested_unless_guessing(conn):
    add(conn, 1, 'BCHP Kamloops', 'Kamloops', vips_id='5', vips_name='Old Traffic Unit')
    data = detachments((9, 'Kamloops'))

    assert len(script.sync(conn, data)['review']) == 1
    assert stored(conn, 1) == ('5', 'Old Traffic Unit')
    script.sync(conn, data, guess_known=True)
    assert stored(conn, 1) == ('9', 'Kamloops')


def test_csv_lists_each_row_with_status(conn, tmp_path):
    add(conn, 1, 'RCMP Port McNeill', 'Port McNeill')
    add(conn, 2, 'Surrey Police Svc.', 'Surrey')
    add(conn, 3, 'RCMP Nowhere', 'Nowhere')
    report = script.sync(conn, detachments((197, 'Port McNeil'), (157, 'Surrey (M)'), (162, 'Surrey (P)')))
    path = tmp_path / 'agency.csv'
    script.write_csv(str(path), script.AGENCY_CSV_COLUMNS, report['csv_rows'])

    with open(path, encoding='utf-8-sig', newline='') as handle:
        rows = list(csv.DictReader(handle))
    assert [(r['agency_id'], r['status'], r['vips_id']) for r in rows] == [
        ('1', 'new', '197'), ('2', 'ambiguous', '157'), ('2', 'ambiguous', '162'), ('3', 'no match', '')]


def test_bchp_maps_to_provincial_and_rcmp_to_municipal(conn):
    add(conn, 1, 'BCHP Squamish', 'Squamish')
    add(conn, 2, 'RCMP Squamish', 'Squamish')
    add(conn, 3, 'BCHP Kelowna', 'Kelowna', vips_id='20', vips_name='Kelowna (M)')
    add(conn, 4, 'RCMP Lake Country', 'Lake Country')
    data = detachments((155, 'Squamish (P)'), (156, 'Squamish (M)'), (19, 'Kelowna (P)'),
                       (20, 'Kelowna (M)'), (210, 'Lake Country'))
    report = script.sync(conn, data)

    assert stored(conn, 1) == ('155', 'Squamish (P)')
    assert stored(conn, 2) == ('156', 'Squamish (M)')
    assert stored(conn, 3) == ('19', 'Kelowna (P)')
    assert stored(conn, 4)[1] == 'Lake Country'
    assert report['ambiguous'] == []
