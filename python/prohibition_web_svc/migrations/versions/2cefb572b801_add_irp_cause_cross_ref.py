"""Add IRP prohibition type to VIPS cause cross-reference.

Revision ID: 2cefb572b801
Revises: ca62074e65bc
"""
from alembic import op
import sqlalchemy as sa


revision = '2cefb572b801'
down_revision = 'ca62074e65bc'
branch_labels = None
depends_on = None


def upgrade():
    irp_cause_cross_ref = op.create_table(
        'irp_cause_cross_ref',
        sa.Column('irp_prohibition_type_code', sa.String(20), primary_key=True),
        sa.Column('vips_original_cause_code', sa.String(10), nullable=False),
    )
    op.bulk_insert(
        irp_cause_cross_ref,
        [
            {'irp_prohibition_type_code': 'BACWARN3', 'vips_original_cause_code': 'IRP3'},
            {'irp_prohibition_type_code': 'BACWARN7', 'vips_original_cause_code': 'IRP7'},
            {'irp_prohibition_type_code': 'BACWARN30', 'vips_original_cause_code': 'IRP30'},
            {'irp_prohibition_type_code': 'BACFAIL', 'vips_original_cause_code': 'IRP90FAIL'},
            {'irp_prohibition_type_code': 'BACREFUSAL', 'vips_original_cause_code': 'IRP90REFUS'},
        ],
    )


def downgrade():
    op.drop_table('irp_cause_cross_ref')
