"""Use local operator IDs and add VIPS operator details.

Existing mappings are discarded and must be reloaded.

Revision ID: 07c4716c9b42
Revises: 2cefb572b801
"""
from alembic import op
import sqlalchemy as sa


revision = '07c4716c9b42'
down_revision = '2cefb572b801'
branch_labels = None
depends_on = None

DETAIL_COLUMNS = (
    'vips_legal_name', 'vips_business_name', 'vips_address_first_line',
    'vips_address_second_line', 'vips_address_third_line', 'vips_city',
    'vips_province_code', 'vips_postal_code', 'vips_phone_numbers', 'vips_fax_numbers',
)


def upgrade():
    connection = op.get_bind()
    connection.execute(sa.text('DELETE FROM ilo_cross_ref'))
    op.add_column(
        'ilo_cross_ref',
        sa.Column('impound_lot_operator_id', sa.Integer(), nullable=True, autoincrement=False),
    )
    for column in DETAIL_COLUMNS:
        column_type = sa.JSON() if column in ('vips_phone_numbers', 'vips_fax_numbers') else sa.String()
        op.add_column('ilo_cross_ref', sa.Column(column, column_type, nullable=True))

    naming = {'pk': 'pk_%(table_name)s'}
    old_pk = sa.inspect(connection).get_pk_constraint('ilo_cross_ref')['name'] or 'pk_ilo_cross_ref'
    with op.batch_alter_table('ilo_cross_ref', naming_convention=naming) as batch:
        batch.drop_constraint(old_pk, type_='primary')
        batch.alter_column('impound_lot_operator_id', existing_type=sa.Integer(), nullable=False)
        batch.create_primary_key('ilo_cross_ref_pkey', ['impound_lot_operator_id'])
        batch.create_foreign_key(
            'ilo_cross_ref_local_id_fkey', 'impound_lot_operator',
            ['impound_lot_operator_id'], ['id'],
        )
        batch.drop_column('ilo_name')


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text('SELECT COUNT(*) FROM ilo_cross_ref')).scalar_one():
        raise RuntimeError('Cannot downgrade ilo_cross_ref without losing new mappings or VIPS details')

    with op.batch_alter_table('ilo_cross_ref') as batch:
        batch.drop_constraint('ilo_cross_ref_local_id_fkey', type_='foreignkey')
        batch.drop_constraint('ilo_cross_ref_pkey', type_='primary')
        batch.add_column(sa.Column('ilo_name', sa.String(), nullable=False))
        batch.create_primary_key('ilo_cross_ref_pkey', ['ilo_name'])
        batch.drop_column('impound_lot_operator_id')
        for column in DETAIL_COLUMNS:
            batch.drop_column(column)
