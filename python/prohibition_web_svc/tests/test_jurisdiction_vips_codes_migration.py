import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

MIGRATION_PATH = (Path(__file__).resolve().parents[1]
                  / 'migrations/versions/5b1d0e7a9c42_fix_vips_jurisdiction_codes.py')

ROWS = [('CA_NF', 'NL', 'Newfoundland'), ('US_NE', 'NA', 'Nebraska'), ('US_TN', 'TS', 'Tennessee'),
        ('US_UM', 'XX', 'Other Foreign Licence'), ('CA_NT', 'NT', 'Northwest Territories'),
        ('CA_BC', 'BC', 'British Columbia')]


def run(*directions):
    spec = importlib.util.spec_from_file_location('jurisdiction_fix', MIGRATION_PATH)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE jurisdiction_cross_ref (jurisdiction_code PRIMARY KEY, '
            'vips_jurisdictions_objectCd, vips_jurisdictions_objectDsc)'))
        connection.execute(sa.text('INSERT INTO jurisdiction_cross_ref VALUES (:c, :v, :d)'),
                           [{'c': c, 'v': v, 'd': d} for c, v, d in ROWS])
        with Operations.context(MigrationContext.configure(connection)):
            for direction in directions:
                getattr(migration, direction)()
        return {r[0]: (r[1], r[2]) for r in connection.execute(sa.text('SELECT * FROM jurisdiction_cross_ref'))}


def test_upgrade_fixes_codes_and_leaves_other_rows():
    rows = run('upgrade')
    assert rows['CA_NF'] == ('NF', 'Newfoundland')
    assert rows['US_NE'] == ('NE', 'Nebraska')
    assert rows['US_TN'] == ('TN', 'Tennessee')
    assert rows['US_UM'] == ('FD', 'Other Foreign Licence')
    assert rows['CA_NT'] == ('NT', 'North West Territories')
    assert rows['CA_BC'] == ('BC', 'British Columbia')


def test_downgrade_restores_previous_values():
    assert run('upgrade', 'downgrade') == {c: (v, d) for c, v, d in ROWS}
