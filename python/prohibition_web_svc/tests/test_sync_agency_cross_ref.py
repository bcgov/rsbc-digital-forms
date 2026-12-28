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


def test_ambiguous_matches_prefer_full_agency_name(conn):
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN')
    report = script.sync(conn, detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby')))

    assert stored(conn, 4) == ('553', 'BCHP - Burnaby')
    assert report['ambiguous'] == []
    assert report['csv_rows'][0]['note'] == 'closest agency name'


def test_equally_close_full_names_remain_ambiguous(conn):
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN')
    report = script.sync(conn, detachments((553, 'BCHP - Burnaby'), (554, 'BCHP Burnaby')))

    assert stored(conn, 4) == (None, None)
    assert len(report['ambiguous']) == 1


def test_weak_full_name_match_remains_ambiguous(conn):
    add(conn, 4, 'CITY OF BURNABY', 'BURNABY')
    report = script.sync(conn, detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby')))

    assert stored(conn, 4) == (None, None)
    assert len(report['ambiguous']) == 1


@pytest.mark.parametrize('bchp_id,rcmp_id', [(4, 52), (52, 4)])
def test_ambiguous_agency_uses_candidate_not_matched_to_another_agency(conn, bchp_id, rcmp_id):
    add(conn, bchp_id, 'BCHP BURNABY', 'PORT MANN')
    add(conn, rcmp_id, 'RCMP BURNABY', 'BURNABY')
    report = script.sync(conn, detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby')))

    assert stored(conn, bchp_id) == ('553', 'BCHP - Burnaby')
    assert stored(conn, rcmp_id) == ('139', 'Burnaby')
    assert not report['ambiguous']
    assert next(row for row in report['csv_rows'] if row['agency_id'] == rcmp_id)['note'] == \
        'only unused ambiguous candidate'


def test_ambiguous_agency_avoids_existing_link(conn):
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN', vips_id='553', vips_name='BCHP - Burnaby')
    add(conn, 52, 'RCMP BURNABY', 'BURNABY')
    script.sync(conn, detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby')))

    assert stored(conn, 4) == ('553', 'BCHP - Burnaby')
    assert stored(conn, 52) == ('139', 'Burnaby')


def test_unambiguous_existing_shared_links_are_preserved(conn):
    add(conn, 1, 'Burnaby', 'Burnaby', vips_id='139', vips_name='Burnaby')
    add(conn, 2, 'Burnaby', 'Burnaby', vips_id='139', vips_name='Burnaby')
    script.sync(conn, detachments((139, 'Burnaby')))

    assert stored(conn, 1) == stored(conn, 2) == ('139', 'Burnaby')


def test_ambiguous_agencies_competing_for_unused_candidate_remain_ambiguous(conn):
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN', vips_id='553', vips_name='BCHP - Burnaby')
    add(conn, 51, 'RCMP BURNABY', 'BURNABY')
    add(conn, 52, 'RCMP BURNABY', 'BURNABY')
    report = script.sync(conn, detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby')))

    assert stored(conn, 51) == stored(conn, 52) == (None, None)
    assert len(report['ambiguous']) == 2


def test_ambiguous_agency_with_no_unused_candidate_remains_ambiguous(conn):
    add(conn, 1, 'Burnaby', 'Burnaby', vips_id='139', vips_name='Burnaby')
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN', vips_id='553', vips_name='BCHP - Burnaby')
    add(conn, 52, 'RCMP BURNABY', 'BURNABY')
    report = script.sync(conn, detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby')))

    assert stored(conn, 52) == (None, None)
    assert len(report['ambiguous']) == 1


def test_unused_candidate_preserves_review_for_stale_stored_name(conn):
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN', vips_id='553', vips_name='BCHP - Burnaby')
    add(conn, 52, 'RCMP BURNABY', 'BURNABY', vips_id='999', vips_name='Old unit')
    data = detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby'))
    report = script.sync(conn, data)

    assert stored(conn, 52) == ('999', 'Old unit')
    assert len(report['review']) == 1
    script.sync(conn, data, guess_known=True)
    assert stored(conn, 52) == ('139', 'Burnaby')


def test_kind_preference_takes_precedence_over_agency_name(conn):
    add(conn, 4, 'BCHP SQUAMISH', 'SQUAMISH')
    script.sync(conn, detachments((155, 'BCHP Squamish (P)'), (156, 'BCHP Squamish (M)')))

    assert stored(conn, 4) == ('155', 'BCHP Squamish (P)')


def test_full_agency_name_tiebreaker_does_not_override_stored_name_review(conn):
    add(conn, 4, 'BCHP BURNABY', 'PORT MANN', vips_id='999', vips_name='Old unit')
    data = detachments((139, 'Burnaby'), (553, 'BCHP - Burnaby'))
    report = script.sync(conn, data)

    assert stored(conn, 4) == ('999', 'Old unit')
    assert len(report['review']) == 1
    script.sync(conn, data, guess_known=True)
    assert stored(conn, 4) == ('553', 'BCHP - Burnaby')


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


def test_unmatched_vips_detachments_appear_at_end_of_log_and_csv(conn, tmp_path, capsys):
    add(conn, 1, 'RCMP Port McNeill', 'Port McNeill')
    add(conn, 2, 'Surrey Police Svc.', 'Surrey')
    add(conn, 3, 'BCHP Kamloops', 'Kamloops', vips_id='999', vips_name='Old unit')
    add(conn, 4, 'Abbotsford', 'Abbotsford', vips_id='92', vips_name='Abbotsford')
    add(conn, 5, 'RCMP Nowhere', 'Nowhere', vips_id='78', vips_name='Former unit')
    data = detachments((197, 'Port McNeil'), (157, 'Surrey (M)'), (162, 'Surrey (P)'),
                       (9, 'Kamloops'), (92, 'Abbotsford'), (78, 'Different unit'),
                       (50, 'Unrelated'), (51, 'Other'))
    report = script.sync(conn, data)
    path = tmp_path / 'agency.csv'
    script.write_csv(str(path), script.AGENCY_CSV_COLUMNS, report['csv_rows'])
    script.print_report(report, verbose=False)

    with open(path, encoding='utf-8-sig', newline='') as handle:
        rows = list(csv.DictReader(handle))
    assert [(row['vips_id'], row['vips_name']) for row in rows if row['status'] == 'Only in VIPS'] == [
        ('50', 'Unrelated'), ('51', 'Other')]
    assert [row['status'] for row in rows[-2:]] == ['Only in VIPS', 'Only in VIPS']
    assert all(not row['agency_id'] and not row['agency_name'] for row in rows[-2:])
    assert len(report['ambiguous']) == 1 and len(report['review']) == 1
    log = capsys.readouterr().out
    assert log.endswith("Only in VIPS: 2\n    VIPS 50 'Unrelated'\n    VIPS 51 'Other'\n")


def test_replaced_link_can_be_reported_as_only_in_vips(conn):
    add(conn, 1, 'BCHP Kelowna', 'Kelowna', vips_id='20', vips_name='Kelowna (M)')
    report = script.sync(conn, detachments((19, 'Kelowna (P)'), (20, 'Kelowna (M)')))

    assert stored(conn, 1) == ('19', 'Kelowna (P)')
    assert [(row['status'], row['vips_id']) for row in report['csv_rows']] == [
        ('updated', 19), ('Only in VIPS', 20)]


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
