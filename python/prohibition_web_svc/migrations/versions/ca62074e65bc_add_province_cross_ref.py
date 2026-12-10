"""Add province to VIPS province and country cross-reference.

Revision ID: ca62074e65bc
Revises: a7c3e1d94b20
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca62074e65bc'
down_revision = 'a7c3e1d94b20'
branch_labels = None
depends_on = None


def upgrade():
    province_cross_ref = op.create_table(
        'province_cross_ref',
        sa.Column('province_code', sa.String(), primary_key=True),
        sa.Column('vips_province_code', sa.String(2), nullable=True),
        sa.Column('vips_country_code', sa.String(3), nullable=False),
    )

    canadian_codes = (
        'BC', 'AB', 'MB', 'NB', 'NS', 'NT', 'NU', 'ON', 'PE', 'QC', 'SK', 'YT',
    )
    us_codes = (
        'WA', 'AK', 'AL', 'AR', 'AZ', 'CA', 'CO', 'CT', 'DC', 'DE', 'FL',
        'GA', 'HI', 'IA', 'ID', 'IL', 'IN', 'KS', 'KY', 'LA', 'MA', 'MD',
        'ME', 'MI', 'MN', 'MO', 'MS', 'MT', 'NC', 'ND', 'NH', 'NJ', 'NM',
        'NV', 'NY', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC', 'SD', 'TX', 'UT',
        'VA', 'VI', 'VT', 'WI', 'WV', 'WY',
    )
    rows = [
        {'province_code': f'CA_{code}', 'vips_province_code': code, 'vips_country_code': 'CAN'}
        for code in canadian_codes
    ] + [
        {'province_code': f'US_{code}', 'vips_province_code': code, 'vips_country_code': 'USA'}
        for code in us_codes
    ] + [
        {'province_code': 'CA_NF', 'vips_province_code': 'NL', 'vips_country_code': 'CAN'},
        {'province_code': 'US_NE', 'vips_province_code': 'NA', 'vips_country_code': 'USA'},
        {'province_code': 'US_TN', 'vips_province_code': 'TS', 'vips_country_code': 'USA'},
        {'province_code': 'ZZ', 'vips_province_code': None, 'vips_country_code': 'OTH'},
    ] + [
        {'province_code': f'US_{code}', 'vips_province_code': None, 'vips_country_code': 'USA'}
        for code in ('AS', 'GU', 'MP', 'PR', 'UM')
    ]
    op.bulk_insert(province_cross_ref, rows)


def downgrade():
    op.drop_table('province_cross_ref')
