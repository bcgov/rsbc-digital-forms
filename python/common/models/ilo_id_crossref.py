from dataclasses import dataclass
from typing import List, Optional

from .base import db


@dataclass
class IloIdCrossRef(db.Model):
    __tablename__ = 'ilo_cross_ref'

    impound_lot_operator_id: int
    vips_impound_lot_operator_id: Optional[int]
    vips_legal_name: Optional[str]
    vips_business_name: Optional[str]
    vips_address_first_line: Optional[str]
    vips_address_second_line: Optional[str]
    vips_address_third_line: Optional[str]
    vips_city: Optional[str]
    vips_province_code: Optional[str]
    vips_postal_code: Optional[str]
    vips_phone_numbers: Optional[List[str]]
    vips_fax_numbers: Optional[List[str]]

    impound_lot_operator_id = db.Column(
        db.Integer, db.ForeignKey('impound_lot_operator.id'), primary_key=True, autoincrement=False
    )
    vips_impound_lot_operator_id = db.Column(db.Integer, nullable=True)
    vips_legal_name = db.Column(db.String, nullable=True)
    vips_business_name = db.Column(db.String, nullable=True)
    vips_address_first_line = db.Column(db.String, nullable=True)
    vips_address_second_line = db.Column(db.String, nullable=True)
    vips_address_third_line = db.Column(db.String, nullable=True)
    vips_city = db.Column(db.String, nullable=True)
    vips_province_code = db.Column(db.String, nullable=True)
    vips_postal_code = db.Column(db.String, nullable=True)
    vips_phone_numbers = db.Column(db.JSON, nullable=True)
    vips_fax_numbers = db.Column(db.JSON, nullable=True)
