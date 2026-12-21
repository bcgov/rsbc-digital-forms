import base64
import binascii
import logging
import uuid
from urllib.parse import quote

import requests
from sqlalchemy.exc import SQLAlchemyError

from python.common import splunk
from python.common.enums import ErrorCode
from python.common.models.event import Event
from python.common.models.submission_event import SubmissionEvent
from python.form_handler import actions, rsi_email
from python.form_handler import actions_vips_irp, actions_vips_vi
from python.form_handler.actions_vips_common import (
    VipsMappingError, get_vips_documents, notice_number, post_vips, post_vips_document, required,
)

VIPS = 'VIPS'
VIPS_API = 'VIPS API'
DOCUMENT_SETTINGS = {
    'vi': ('impoundments', 'VI_number', 'MV2721'),
    'irp': ('prohibitions', 'irp_number', 'MV2723'),
}

def get_submission_event_id(**args)->tuple:
    args['destination']=VIPS
    return actions.get_submission_event_id(**args)


def get_api_submission_event(**args):
    try:
        with args['app'].app_context():
            event = args['db'].session.query(SubmissionEvent).filter_by(
                form_ref_id=args['storage_ref']['form_ref_id'], destination=VIPS_API
            ).one_or_none()
            if event is None:
                # Forms saved before this destination was introduced must not be sent on retry.
                logging.warning('No VIPS API submission event for pre-existing form %s',
                                args['storage_ref']['form_ref_id'])
                args[VIPS_API] = {'status': 'sent'}
            else:
                args['submission_event_id'] = event.submission_event_id
                args[VIPS_API] = {'status': event.status}
    except SQLAlchemyError:
        logging.exception('Unable to load VIPS API submission event')
        return False, args
    return True, args


def set_api_processing(**args):
    return set_api_status('processing', args)


def set_api_sent(**args):
    return set_api_status('sent', args)


def set_api_error(**args):
    return set_api_status('error', args)


def set_api_status(status, args):
    try:
        with args['app'].app_context():
            if status == 'sent' and args['event_type'] == 'vi':
                event = args['db'].session.query(Event).filter(
                    Event.event_id == args['message']['event_id']).one()
                if event.vi_sent_status == 'retrying':
                    event.vi_sent_status = 'sent'
            actions._update_submission_event_status(args['db'], args['submission_event_id'], status)
            args['db'].session.commit()
    except SQLAlchemyError:
        logging.exception('Unable to update VIPS API submission status')
        return False, args
    return True, args


def prepare_api_payload(**args):
    try:
        builder = {'vi': actions_vips_vi, 'irp': actions_vips_irp}[args['event_type']]
        with args['app'].app_context():
            args['vips_api_payload'] = builder.build_payload(
                args['db'].session, args['event_data'], args['form_data'],
                args['user_data'], args['agency_data'])
    except (VipsMappingError, SQLAlchemyError) as exc:
        logging.error('Cannot prepare VIPS API submission for event %s: %s',
                      args['message'].get('event_id'), exc)
        args['error'] = {
            'error_code': ErrorCode.E11 if isinstance(exc, VipsMappingError) else ErrorCode.E12,
            'error_details': f'Cannot prepare VIPS API submission: {exc}',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
            'func': prepare_api_payload,
        }
        return False, args
    return True, args


def log_vips_failure(service, args, exc):
    log_message = '%s failed for event %s, request %s: %s'
    log_args = (service, args['message'].get('event_id'), args['request_id'], exc)
    response = getattr(exc, 'response', None)
    response_body = getattr(response, 'text', None)
    if response_body:
        logging.error(log_message + '; response body: %s', *log_args, response_body)
    else:
        logging.error(log_message, *log_args)


def send_api_payload(**args):
    args['request_id'] = str(uuid.uuid4())
    try:
        endpoint = {'vi': 'impoundments', 'irp': 'prohibitions'}[args['event_type']]
        response = post_vips(endpoint, args['vips_api_payload'], args['request_id'])
    except (requests.RequestException, VipsMappingError, ValueError) as exc:
        log_vips_failure('VIPS API submission', args, exc)
        args['error'] = {
            'error_code': ErrorCode.E12,
            'error_details': f'VIPS API submission failed (request {args["request_id"]}): {exc}',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
            'func': send_api_payload,
        }
        args['splunk_data'] = {
            'event': 'VIPS API submission failed',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
        }
        return False, args
    args['splunk_data'] = {
        'event': 'VIPS API submission sent',
        'event_id': args['message'].get('event_id'),
        'event_type': args['event_type'],
    }
    args['vips_notice_exists'] = response.status_code == 409
    if response.status_code == 201:
        try:
            response_data = response.json()
        except ValueError:
            logging.warning('VIPS API returned invalid JSON for request %s', args['request_id'])
        else:
            id_field = {'vi': 'impoundmentId', 'irp': 'prohibitionId'}[args['event_type']]
            if isinstance(response_data, dict) and response_data.get(id_field) is not None:
                args['splunk_data'][id_field] = response_data[id_field]
    return True, args


def check_api_documents(**args):
    args['vips_document_exists'] = False
    if not args.get('vips_notice_exists'):
        return True, args
    args['request_id'] = str(uuid.uuid4())
    try:
        endpoint, number_key, document_type = DOCUMENT_SETTINGS[args['event_type']]
        number = notice_number(args['form_data'].get(number_key), 'notice number')
        documents = get_vips_documents(
            f'{endpoint}/{quote(number, safe="")}/documents', args['request_id'])
    except (requests.RequestException, VipsMappingError, ValueError) as exc:
        log_vips_failure('VIPS document list', args, exc)
        args['error'] = {
            'error_code': ErrorCode.E12,
            'error_details': f'VIPS document list failed (request {args["request_id"]}): {exc}',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
            'func': check_api_documents,
        }
        args['splunk_data'] = {
            'event': 'VIPS document list failed',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
        }
        return False, args
    match = next((doc for doc in documents if doc.get('documentTypeCd') == document_type), None)
    args['vips_document_exists'] = match is not None
    args['splunk_data'] = {
        'event': 'VIPS document already exists' if match is not None else 'VIPS document not found',
        'event_id': args['message'].get('event_id'),
        'event_type': args['event_type'],
    }
    if match is not None and match.get('documentId') is not None:
        args['splunk_data']['documentId'] = match['documentId']
    return True, args


def send_api_document(**args):
    if args.get('vips_document_exists'):
        return True, args
    args['request_id'] = str(uuid.uuid4())
    error_code = ErrorCode.E11
    try:
        endpoint, number_key, document_type = DOCUMENT_SETTINGS[args['event_type']]
        number = notice_number(args['form_data'].get(number_key), 'notice number')
        encoded_pdf = required(args.get('file_data'), 'PDF')
        try:
            pdf = base64.b64decode(encoded_pdf, validate=True)
        except (binascii.Error, ValueError, TypeError) as exc:
            raise VipsMappingError('Invalid base64 PDF') from exc
        if not pdf or len(pdf) > 3 * 1024 * 1024:
            raise VipsMappingError('PDF must be nonempty and no larger than 3 MiB')
        error_code = ErrorCode.E12
        response = post_vips_document(
            f'{endpoint}/{quote(str(number), safe="")}/documents', pdf, document_type, args['request_id'])
    except (requests.RequestException, VipsMappingError, ValueError) as exc:
        log_vips_failure('VIPS document upload', args, exc)
        args['error'] = {
            'error_code': error_code,
            'error_details': f'VIPS document upload failed (request {args["request_id"]}): {exc}',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
            'func': send_api_document,
        }
        args['splunk_data'] = {
            'event': 'VIPS document upload failed',
            'event_id': args['message'].get('event_id'),
            'event_type': args['event_type'],
        }
        return False, args
    args['splunk_data'] = {
        'event': 'VIPS document uploaded',
        'event_id': args['message'].get('event_id'),
        'event_type': args['event_type'],
    }
    try:
        response_data = response.json()
    except ValueError:
        logging.warning('VIPS document upload returned invalid JSON for request %s', args['request_id'])
    else:
        if isinstance(response_data, dict) and response_data.get('documentId') is not None:
            args['splunk_data']['documentId'] = response_data['documentId']
    return True, args


def send_to_vips_actions() -> list:
    return [ 
        {"try": get_submission_event_id, "event": VIPS, "fail": [
                {"try": actions.add_to_retry_queue, "fail": []},
                {"try": actions.update_event_status_hold, "fail": []},
        ]},
        {"try": actions.update_event_status_processing, "event": VIPS, "fail": []},
        {"try": rsi_email.event_to_vips_dps, "event": VIPS, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
            {"try": actions.update_event_status_hold, "fail": []},
        ]},
        {"try": actions.update_event_status, "event": VIPS, "fail": []},
        {"try": splunk.log_to_splunk, "event": VIPS, "fail": []},
    ]


def send_to_vips_api_actions() -> list:
    return [
        {"try": get_api_submission_event, "event": VIPS_API, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
        ]},
        {"try": set_api_processing, "event": VIPS_API, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
        ]},
        {"try": prepare_api_payload, "event": VIPS_API, "fail": [
            {"try": actions.record_event_error, "fail": []},
            {"try": actions.add_to_persistent_failed_queue, "fail": []},
            {"try": set_api_error, "fail": []},
        ]},
        {"try": send_api_payload, "event": VIPS_API, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
            {"try": actions.record_event_error, "fail": []},
            {"try": actions.update_event_status_hold, "fail": []},
            {"try": splunk.log_to_splunk, "fail": []},
        ]},
        {"try": splunk.log_to_splunk, "event": VIPS_API, "fail": []},
        {"try": check_api_documents, "event": VIPS_API, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
            {"try": actions.record_event_error, "fail": []},
            {"try": actions.update_event_status_hold, "fail": []},
            {"try": splunk.log_to_splunk, "fail": []},
        ]},
        {"try": splunk.log_to_splunk, "event": VIPS_API, "fail": []},
        {"try": send_api_document, "event": VIPS_API, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
            {"try": actions.record_event_error, "fail": []},
            {"try": actions.update_event_status_hold, "fail": []},
            {"try": splunk.log_to_splunk, "fail": []},
        ]},
        {"try": splunk.log_to_splunk, "event": VIPS_API, "fail": []},
        {"try": set_api_sent, "event": VIPS_API, "fail": [
            {"try": actions.add_to_retry_queue, "fail": []},
        ]},
    ]