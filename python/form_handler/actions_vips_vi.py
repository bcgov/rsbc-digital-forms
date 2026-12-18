"""Build VIPS impoundment requests from VI forms."""
import csv
import logging

from python.common.models.impound_reason_codes import ImpoundReasonCodes
from python.common.models.ilo_id_crossref import IloIdCrossRef
from python.common.models.vehicle import Vehicle
from python.common.models.vehicle_colour import VehicleColour
from python.common.models.vehicle_style import VehicleStyle
from python.form_handler.actions_vips_common import (
    VipsMappingError, city_name, date_value, detachment, jurisdiction, lookup,
    notice_number, officer, registration, required,
)


def vehicle_colours(session, value):
    if not value:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith('{') and text.endswith('}'):
            text = text[1:-1]
        elif '{' in text or '}' in text:
            raise VipsMappingError('Invalid vehicle colour codes')
        codes = next(csv.reader([text], skipinitialspace=True))
    elif isinstance(value, (list, tuple)):
        codes = value
    else:
        raise VipsMappingError('Invalid vehicle colour codes')
    names = []
    for code in codes:
        if not isinstance(code, str) or not code.strip():
            if code == '' and len(codes) == 1:
                continue
            raise VipsMappingError('Invalid vehicle colour code')
        colour = lookup(session, VehicleColour, code.strip(), 'vehicle colour', is_required=False)
        if colour and colour.display_name:
            names.append(colour.display_name)
        elif colour:
            logging.warning('No optional vehicle colour display name for %s', code)
    return ', '.join(names) or None


def build_payload(session, event, form, user, agency):
    logging.verbose('Building VIPS impoundment payload for VI form')
    reasons = []
    for fields, code in [
        (('prohibited', 'suspended'), 'IDEPPROHIB'),
        (('excessive_speed',), 'EXSPEED'), (('street_racing',), 'RACE'),
        (('stunt_driving',), 'STUNT'), (('motorcycle_seating',), 'SITTING'),
        (('motorcycle_restrictions',), 'MCUNLIC'), (('unlicensed',), 'IDEPUNLIC'),
    ]:
        if any(form.get(field) for field in fields):
            reasons.append(code)
    if form.get('irp_impound_duration'):
        reasons.append(form['irp_impound_duration'])
    if not reasons:
        raise VipsMappingError('At least one impoundment reason is required')
    codes = [required(lookup(session, ImpoundReasonCodes, reason, 'impound reason').vips_value_cd,
                      'VIPS impoundment cause') for reason in reasons]
    impoundment = {
        'impoundmentDt': date_value(form.get('date_of_impound'), 'impoundment date'),
        'impoundmentNoticeNo': notice_number(form.get('VI_number'), 'VI notice number'),
        'originalCauseCds': list(dict.fromkeys(codes)),
        'policeDetachmentId': detachment(session, agency),
        'policeFileNo': required(event.get('agency_file_no'), 'police file number', 15),
        **officer(user),
    }
    if event.get('driver_jurisdiction'):
        code = jurisdiction(session, event['driver_jurisdiction'])
        if code:
            impoundment['dlJurisdictionCd'] = code
    if event.get('driver_licence_no'):
        impoundment['driverLicenceNo'] = event['driver_licence_no']
    if event.get('impound_lot_operator'):
        lot = lookup(session, IloIdCrossRef, event['impound_lot_operator'], 'impound lot', is_required=False)
        if lot and lot.vips_impound_lot_operator_id is not None:
            impoundment['impoundLotOperatorId'] = lot.vips_impound_lot_operator_id
        elif lot:
            logging.warning('No optional VIPS lot id for %s', event['impound_lot_operator'])
    location = [event.get('intersection_or_address_of_offence'),
                city_name(session, event.get('offence_city'))]
    if any(location):
        impoundment['seizureLocationTxt'] = ', '.join(filter(None, location))
    vehicle = {'registrationNo': required(event.get('vehicle_registration_no'), 'vehicle registration number', 15)}
    for source, target in [
        ('vehicle_plate_no', 'licencePlateNo'), ('vehicle_vin_no', 'vehicleIdentificationNo'),
        ('vehicle_type', 'vehicleTypeCd'),
    ]:
        if event.get(source) is not None:
            vehicle[target] = str(event[source])
    colours = vehicle_colours(session, event.get('vehicle_colour'))
    if colours:
        vehicle['vehicleColourTxt'] = colours
    if event.get('vehicle_jurisdiction'):
        code = jurisdiction(session, event['vehicle_jurisdiction'])
        if code:
            vehicle['lpJurisdictionCd'] = code
    if event.get('vehicle_year'):
        try:
            vehicle['manufacturedYy'] = int(event['vehicle_year'])
        except (TypeError, ValueError) as exc:
            raise VipsMappingError('Invalid vehicle year') from exc
    if event.get('vehicle_mk_md'):
        make_model = session.query(Vehicle).filter(
            (Vehicle.mk + '-' + Vehicle.md) == event['vehicle_mk_md']).first()
        if make_model is None:
            logging.warning('No optional vehicle make/model mapping for %s', event['vehicle_mk_md'])
        else:
            make, _, model = (make_model.search or '').partition(' - ')
            make, model = make.strip(), model.strip()
            if make:
                vehicle['vehicleMakeTxt'] = make
            if model:
                vehicle['vehicleModelTxt'] = model
            if not make and not model:
                logging.warning('No optional vehicle make/model description for %s', event['vehicle_mk_md'])
    if event.get('vehicle_style'):
        style = lookup(session, VehicleStyle, event['vehicle_style'], 'vehicle style', is_required=False)
        if style and style.name:
            vehicle['vehicleStyleTxt'] = style.name
    registrations = [registration(session, event, 'DRVR')]
    driver_is_owner = str(form.get('driver_is_regist_owner') or '').upper() in ('YES', 'TRUE', '1')
    if not driver_is_owner and (event.get('owned_by_corp') or event.get('regist_owner_first_name') or
                                event.get('regist_owner_last_name') or event.get('corporation_name')):
        registrations.append(registration(session, event, 'REGOWN'))
    return {'impoundment': impoundment, 'registrations': registrations, 'vehicle': vehicle}
