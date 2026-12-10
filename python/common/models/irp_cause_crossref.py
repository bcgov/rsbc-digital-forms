from dataclasses import dataclass

from .base import db


@dataclass
class IRPCauseCrossRef(db.Model):
    __tablename__ = 'irp_cause_cross_ref'

    irp_prohibition_type_code: str
    vips_original_cause_code: str

    irp_prohibition_type_code = db.Column(db.String(20), primary_key=True)
    vips_original_cause_code = db.Column(db.String(10), nullable=False)
