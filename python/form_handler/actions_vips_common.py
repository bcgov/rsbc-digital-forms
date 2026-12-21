"""Shared VIPS API authentication, reference lookups and registration mapping."""
import logging
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import requests

from python.common.models.agency_crossref import AgencyCrossref
from python.common.models.jurisdiction_crossref import JurisdictionCrossRef
from python.common.models.province_crossref import ProvinceCrossRef
from python.common.models.city import City
from python.form_handler.config import Config


class VipsMappingError(ValueError):
    """Data needed for a VIPS submission is missing or unmapped."""


def required(value, label, max_length=None):
    if value is None or not str(value).strip():
        raise VipsMappingError(f'{label} is required')
    if max_length and len(str(value)) > max_length:
        raise VipsMappingError(f'{label} exceeds {max_length} characters')
    return value


def notice_number(value, label):
    value = required(value, label)
    value = str(value)
    if re.fullmatch(r'[0-9]{9}', value) is None:
        raise VipsMappingError(f'{label} must contain exactly 9 digits, including the check digit')
    return value[:-1]


def date_value(value, label, pacific=False):
    required(value, label)
    if not isinstance(value, date):
        raise VipsMappingError(f'{label} must be a date')
    if isinstance(value, datetime) and pacific:
        value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
        value = value.astimezone(ZoneInfo('America/Vancouver'))
    return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()


def lookup(session, model, key, label, *, is_required=True):
    result = session.get(model, key)
    if result is None:
        if is_required:
            raise VipsMappingError(f'No {label} mapping for {key}')
        logging.warning('No optional %s mapping for %s', label, key)
    return result


def jurisdiction(session, value):
    if not value:
        return None
    reference = lookup(session, JurisdictionCrossRef, value, 'jurisdiction', is_required=False)
    if reference is None:
        return None
    if not reference.vips_jurisdictions_objectCd:
        logging.warning('No optional VIPS jurisdiction code for %s', value)
        return None
    return reference.vips_jurisdictions_objectCd


def detachment(session, agency):
    agency_id = required(agency.get('id'), 'agency id')
    value = required(lookup(session, AgencyCrossref, agency_id, 'agency')
                     .vips_policedetachments_agency_id, 'VIPS police detachment id')
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise VipsMappingError('Invalid VIPS police detachment id') from exc


def city_name(session, value):
    if not value:
        return None
    city = session.query(City).filter(City.objectCd == value).first()
    if city is None:
        logging.warning('No optional city mapping for %s', value)
        return None
    return city.objectDsc


def registration(session, event, role):
    owner = role == 'REGOWN'
    prefix = 'regist_owner_' if owner else 'driver_'
    result = {'registrationRoleCd': role, 'addresses': []}
    if owner and event.get('owned_by_corp'):
        result['organizationNm'] = required(event.get('corporation_name'), 'corporation name')
    else:
        for source, target in [('first_name' if owner else 'given_name', 'firstGivenNm'),
                               ('last_name', 'surnameNm')]:
            if event.get(prefix + source) and event[prefix + source].strip():
                result[target] = event[prefix + source]
        if not any(result.get(key) for key in ('firstGivenNm', 'surnameNm')):
            raise VipsMappingError(f'{role} registration requires a name')
    address = {'registrationAddressTypeCd': 'BUSI' if owner and event.get('owned_by_corp') else 'RES'}
    for source, target in [('address', 'addressFirstLineTxt'), ('city', 'cityNm'),
                           ('postal', 'postalCodeTxt')]:
        if event.get(prefix + source):
            address[target] = event[prefix + source]
    province = event.get(prefix + 'prov')
    if province:
        reference = lookup(session, ProvinceCrossRef, province, 'province', is_required=False)
        if reference:
            if reference.vips_province_code:
                address['provinceCd'] = reference.vips_province_code
            if reference.vips_country_code:
                address['countryNm'] = reference.vips_country_code
    if len(address) > 1:
        result['addresses'].append(address)
    if not owner:
        licence = {}
        if event.get('driver_dob'):
            licence['birthDt'] = date_value(event['driver_dob'], 'driver date of birth')
        if event.get('driver_licence_no'):
            licence['driverLicenceNo'] = event['driver_licence_no']
        if event.get('driver_jurisdiction'):
            code = jurisdiction(session, event['driver_jurisdiction'])
            if code:
                licence['dlJurisdictionCd'] = code
        if licence:
            result['licence'] = licence
    return result


def officer(user):
    result = {}
    name = ' '.join(filter(None, (user.get('first_name'), user.get('last_name'))))
    if name:
        result['policeOfficerNm'] = name
    if user.get('badge_number'):
        result['policeOfficerNo'] = user['badge_number']
    return result


def vips_auth_header():
    settings = (Config.VIPS_API_ROOT_URL, Config.VIPS_TOKEN_URL,
                Config.VIPS_CLIENT_ID, Config.VIPS_CLIENT_SECRET)
    if not all(settings):
        raise VipsMappingError('VIPS API URL and OAuth credentials must be configured')
    token_response = requests.post(
        Config.VIPS_TOKEN_URL, data={'grant_type': 'client_credentials'},
        auth=(Config.VIPS_CLIENT_ID, Config.VIPS_CLIENT_SECRET), timeout=60)
    token_response.raise_for_status()
    token_data = token_response.json()
    if not isinstance(token_data, dict):
        raise VipsMappingError('Invalid VIPS token response')
    token = required(token_data.get('access_token'), 'VIPS access token')
    return {'Authorization': f'Bearer {token}'}


def post_vips(endpoint, payload, correlation_id):
    headers = vips_auth_header()
    headers['X-Correlation-ID'] = correlation_id
    logging.debug('sending request to VIPS endpoint %s with correlation ID %s', endpoint, correlation_id)
    logging.verbose('VIPS payload: %s', payload)
    response = requests.post(
        f'{Config.VIPS_API_ROOT_URL.rstrip("/")}/{endpoint}', json=payload,
        headers=headers, timeout=60)
    if response.status_code == 409:
        logging.warning('VIPS returned 409 for %s; treating existing notice as success', endpoint)
    elif response.status_code != 201:
        raise requests.HTTPError(f'VIPS {endpoint} returned HTTP {response.status_code}', response=response)
    return response


def get_vips_documents(endpoint, correlation_id):
    headers = vips_auth_header()
    headers['X-Correlation-ID'] = correlation_id
    logging.debug('listing VIPS documents at %s with correlation ID %s', endpoint, correlation_id)
    response = requests.get(
        f'{Config.VIPS_API_ROOT_URL.rstrip("/")}/{endpoint}', headers=headers, timeout=60)
    if response.status_code != 200:
        raise requests.HTTPError(
            f'VIPS document list returned HTTP {response.status_code}', response=response)
    documents = response.json()
    if (not isinstance(documents, list) or
            any(not isinstance(item, dict) or
                (item.get('documentTypeCd') is not None and not isinstance(item['documentTypeCd'], str))
                for item in documents)):
        raise ValueError('Invalid VIPS document list response')
    return documents


def post_vips_document(endpoint, pdf, document_type, correlation_id):
    headers = vips_auth_header()
    headers['X-Correlation-ID'] = correlation_id
    logging.debug('sending VIPS document to %s with correlation ID %s', endpoint, correlation_id)
    response = requests.post(
        f'{Config.VIPS_API_ROOT_URL.rstrip("/")}/{endpoint}',
        data={'documentTypeCd': document_type},
        files={'file': ('notice.pdf', pdf, 'application/pdf')},
        headers=headers, timeout=60)
    if response.status_code != 201:
        raise requests.HTTPError(
            f'VIPS document upload returned HTTP {response.status_code}', response=response)
    return response
