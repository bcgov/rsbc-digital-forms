from dataclasses import dataclass
from typing import Optional

from .base import db


@dataclass
class ProvinceCrossRef(db.Model):
    __tablename__ = 'province_cross_ref'

    province_code: str
    vips_province_code: Optional[str]
    vips_country_code: str

    province_code = db.Column(db.String, primary_key=True)
    vips_province_code = db.Column(db.String(2), nullable=True)
    vips_country_code = db.Column(db.String(3), nullable=False)
