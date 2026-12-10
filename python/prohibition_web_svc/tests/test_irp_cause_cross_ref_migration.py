import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from python.common.models import IRPCauseCrossRef


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / 'migrations/versions/2cefb572b801_add_irp_cause_cross_ref.py'
)


def test_seeded_mappings_and_migration_reversal():
    spec = importlib.util.spec_from_file_location('irp_cause_cross_ref_migration', MIGRATION_PATH)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine('sqlite://')

    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()
            table = IRPCauseCrossRef.__table__
            rows = {
                row.irp_prohibition_type_code: row.vips_original_cause_code
                for row in connection.execute(sa.select(table))
            }
            assert rows == {
                'BACWARN3': 'IRP3',
                'BACWARN7': 'IRP7',
                'BACWARN30': 'IRP30',
                'BACFAIL': 'IRP90FAIL',
                'BACREFUSAL': 'IRP90REFUS',
            }

            migration.downgrade()
            assert not sa.inspect(connection).has_table('irp_cause_cross_ref')
            migration.upgrade()
            assert connection.scalar(sa.select(sa.func.count()).select_from(table)) == 5

    engine.dispose()
