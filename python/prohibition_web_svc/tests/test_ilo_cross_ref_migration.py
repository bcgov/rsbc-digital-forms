import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from python.common.models import IloIdCrossRef


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / 'migrations/versions/07c4716c9b42_refactor_ilo_cross_ref.py'
)


@pytest.fixture
def legacy_database():
    spec = importlib.util.spec_from_file_location('ilo_cross_ref_migration', MIGRATION_PATH)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE impound_lot_operator (id INTEGER PRIMARY KEY, name VARCHAR)'
        ))
        connection.execute(sa.text(
            'CREATE TABLE ilo_cross_ref (ilo_name VARCHAR PRIMARY KEY, '
            'vips_impound_lot_operator_id INTEGER)'
        ))
        connection.execute(sa.text(
            "INSERT INTO impound_lot_operator VALUES (1, 'Matched'), (2, 'Matched')"
        ))
        connection.execute(sa.text(
            "INSERT INTO ilo_cross_ref VALUES ('Matched', 123), ('Unmatched', 456)"
        ))
        with Operations.context(MigrationContext.configure(connection)):
            yield connection, migration
    engine.dispose()


def test_upgrade_discards_legacy_mappings_and_stores_vips_details(legacy_database):
    connection, migration = legacy_database
    migration.upgrade()
    table = IloIdCrossRef.__table__
    assert connection.scalar(sa.select(sa.func.count()).select_from(table)) == 0
    assert sa.inspect(connection).get_pk_constraint('ilo_cross_ref')['constrained_columns'] == [
        'impound_lot_operator_id'
    ]
    assert 'ilo_name' not in {column['name'] for column in sa.inspect(connection).get_columns('ilo_cross_ref')}
    assert type(table.c.vips_impound_lot_operator_id.type) is sa.Integer

    details = {
        'impound_lot_operator_id': 1,
        'vips_impound_lot_operator_id': 123,
        'vips_legal_name': 'Legal name',
        'vips_business_name': 'Business name',
        'vips_address_first_line': 'Line 1',
        'vips_address_second_line': 'Line 2',
        'vips_address_third_line': 'Line 3',
        'vips_city': 'City',
        'vips_province_code': 'BC',
        'vips_postal_code': 'V0V 0V0',
        'vips_phone_numbers': ['123', '456'],
        'vips_fax_numbers': ['789', '012'],
    }
    connection.execute(table.insert().values(**details))
    row = connection.execute(sa.select(table)).one()
    assert {name: getattr(row, name) for name in details} == details
    with pytest.raises(RuntimeError, match='without losing'):
        migration.downgrade()


def test_downgrade_restores_empty_legacy_schema(legacy_database):
    connection, migration = legacy_database
    migration.upgrade()
    migration.downgrade()
    assert connection.scalar(sa.text('SELECT COUNT(*) FROM ilo_cross_ref')) == 0
    assert sa.inspect(connection).get_pk_constraint('ilo_cross_ref')['constrained_columns'] == [
        'ilo_name'
    ]
    migration.upgrade()
    assert connection.scalar(sa.select(sa.func.count()).select_from(IloIdCrossRef.__table__)) == 0
