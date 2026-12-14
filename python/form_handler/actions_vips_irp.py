"""Build VIPS prohibition requests from IRP forms."""
from datetime import datetime
from zoneinfo import ZoneInfo

from python.common.models.irp_cause_crossref import IRPCauseCrossRef
from python.form_handler.actions_vips_common import (
    VipsMappingError, city_name, date_value, detachment, lookup, officer, registration, required,
)


def build_payload(session, event, form, user, agency):
    seized = str(form.get('driver_licence_seized') or '').upper()
    if seized not in ('YES', 'NO'):
        raise VipsMappingError('Driver licence seized must be YES or NO')
    cause = lookup(session, IRPCauseCrossRef,
                   required(form.get('irp_prohibition_type'), 'IRP prohibition type'), 'IRP cause')
    prohibition = {
        'driverLicenceSeized': seized == 'YES',
        # TODO: Remove effectiveDt when VIPS no longer requires it.
        'effectiveDt': datetime.now(ZoneInfo('America/Vancouver')).date().isoformat(),
        'noticeServedDt': date_value(event.get('confirmation_of_service_date'), 'service date', pacific=True),
        'noticeTypeCd': 'IRP',
        'originalCauseCd': required(cause.vips_original_cause_code, 'VIPS IRP cause'),
        'policeDetachmentId': detachment(session, agency),
        'prohibitionNoticeNo': required(form.get('irp_number'), 'IRP notice number', 12),
        **officer(user),
    }
    for source, target in [('agency_file_no', 'policeFileNo'),
                           ('intersection_or_address_of_offence', 'streetDetailsTxt')]:
        if event.get(source):
            prohibition[target] = event[source]
    if event.get('offence_city'):
        city = city_name(session, event['offence_city'])
        if city:
            prohibition['cityNm'] = city
    return {'prohibition': prohibition, 'registration': registration(session, event, 'DRVR')}
