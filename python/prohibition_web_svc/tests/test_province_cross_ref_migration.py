import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from python.common.models import ProvinceCrossRef


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / 'migrations/versions/ca62074e65bc_add_province_cross_ref.py'
)


@pytest.fixture
def migrated_database():
    spec = importlib.util.spec_from_file_location('province_cross_ref_migration', MIGRATION_PATH)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine('sqlite://')
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()
            yield connection, migration
    engine.dispose()


def test_seeded_mappings_and_model_match(migrated_database):
    connection, _ = migrated_database
    table = ProvinceCrossRef.__table__
    rows = {
        row.province_code: (row.vips_province_code, row.vips_country_code)
        for row in connection.execute(sa.select(table))
    }

    assert len(rows) == 71
    assert rows['CA_BC'] == ('BC', 'CAN')
    assert rows['US_WA'] == ('WA', 'USA')
    assert rows['CA_NF'] == ('NL', 'CAN')
    assert rows['US_NE'] == ('NA', 'USA')
    assert rows['US_TN'] == ('TS', 'USA')
    assert rows['ZZ'] == (None, 'OTH')
    assert {code for code, (province, _) in rows.items() if province is None} == {
        'US_AS', 'US_GU', 'US_MP', 'US_PR', 'US_UM', 'ZZ'
    }
    assert all(rows[code][1] == 'USA' for code in ('US_AS', 'US_GU', 'US_MP', 'US_PR', 'US_UM'))


def test_migration_downgrade_and_reupgrade(migrated_database):
    connection, migration = migrated_database
    migration.downgrade()
    assert not sa.inspect(connection).has_table('province_cross_ref')

    migration.upgrade()
    assert connection.scalar(sa.select(sa.func.count()).select_from(ProvinceCrossRef.__table__)) == 71
