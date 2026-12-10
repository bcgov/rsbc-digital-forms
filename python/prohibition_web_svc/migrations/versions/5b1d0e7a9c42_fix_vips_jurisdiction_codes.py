"""Fix VIPS jurisdiction codes in jurisdiction_cross_ref.

Newfoundland, Nebraska and Tennessee carried PRIME codes (NL, NA, TS) instead of the
VIPS codes (NF, NE, TN); U.S. Minor Outlying Islands pointed at VIPS "Unknown" (XX)
instead of "Other Foreign Licence" (FD).

Revision ID: 5b1d0e7a9c42
Revises: 07c4716c9b42
"""
from alembic import op
import sqlalchemy as sa


revision = '5b1d0e7a9c42'
down_revision = '07c4716c9b42'
branch_labels = None
depends_on = None

# jurisdiction_code, (old code, old description), (new code, new description)
FIXES = [
    ('CA_NF', ('NL', 'Newfoundland'), ('NF', 'Newfoundland')),
    ('US_NE', ('NA', 'Nebraska'), ('NE', 'Nebraska')),
    ('US_TN', ('TS', 'Tennessee'), ('TN', 'Tennessee')),
    ('US_UM', ('XX', 'Other Foreign Licence'), ('FD', 'Other Foreign Licence')),
    ('CA_NT', ('NT', 'Northwest Territories'), ('NT', 'North West Territories')),
]


def _apply(old_index, new_index):
    statement = sa.text(
        'UPDATE jurisdiction_cross_ref '
        'SET "vips_jurisdictions_objectCd" = :new_code, "vips_jurisdictions_objectDsc" = :new_desc '
        'WHERE jurisdiction_code = :jurisdiction_code AND "vips_jurisdictions_objectCd" = :old_code'
    )
    for fix in FIXES:
        old, new = fix[old_index], fix[new_index]
        op.get_bind().execute(statement, {
            'jurisdiction_code': fix[0], 'old_code': old[0], 'new_code': new[0], 'new_desc': new[1]})


def upgrade():
    _apply(1, 2)


def downgrade():
    _apply(2, 1)
