import json
import logging

from python.common import ride_actions
from python.common.enums import ErrorCode
from python.common.helper import date_time_to_local_tz_string, format_date_only
from python.common.models import (
    Agency,
    Submission,
    SubmissionEvent,
    SubmissionFormRef,
    TarAdditionalCollisionDetails,
    TarCollision,
    TarLocation,
    User,
)


def set_mv6020_submission_event(**args) -> tuple:
    application = args.get('app')
    db = args.get('db')
    message = args.get('message') or {}
    submission_event_id = message.get('submission_event_id')
    submission_id = message.get('submission_id') or message.get('event_id')

    try:
        with application.app_context():
            if submission_event_id is not None:
                event = db.session.query(SubmissionEvent) \
                    .filter(
                        SubmissionEvent.submission_event_id == submission_event_id,
                        SubmissionEvent.destination == 'ODW',
                    ) \
                    .one_or_none()
            else:
                form_ref = db.session.query(SubmissionFormRef) \
                    .filter(
                        SubmissionFormRef.submission_id == submission_id,
                        SubmissionFormRef.form_type == 'MV6020',
                    ) \
                    .one_or_none()
                if form_ref is None:
                    raise LookupError('MV6020 form reference not found')
                event = db.session.query(SubmissionEvent) \
                    .filter(
                        SubmissionEvent.form_ref_id == form_ref.form_ref_id,
                        SubmissionEvent.destination == 'ODW',
                    ) \
                    .one_or_none()

        if event is None:
            raise LookupError('MV6020 ODW submission event not found')
        args['submission_event_id'] = event.submission_event_id
        args['MV6020'] = {'status': event.status}
        args['submission_id'] = submission_id
        if event.status == 'sent':
            args['event_status'] = 'sent'
        return True, args
    except Exception as e:
        logging.exception(e)
        args['error'] = {
            'error_code': ErrorCode.E03,
            'error_details': str(e),
            'event_id': submission_id,
            'event_type': 'mv6020',
            'func': set_mv6020_submission_event,
        }
        return False, args


def get_mv6020_data(**args) -> tuple:
    if args.get('event_status') == 'sent':
        return True, args

    application = args.get('app')
    db = args.get('db')
    submission_id = args.get('submission_id')
    try:
        with application.app_context():
            submission = db.session.query(Submission) \
                .filter(Submission.submission_id == submission_id) \
                .one_or_none()
            if submission is None:
                raise LookupError('MV6020 submission not found')

            collision = db.session.query(TarCollision) \
                .filter(
                    TarCollision.submission_id == submission_id,
                    TarCollision.revision == 0,
                ) \
                .one_or_none()
            if collision is None:
                raise LookupError('Original MV6020 collision not found')

            location = db.session.query(TarLocation) \
                .filter(
                    TarLocation.collision_case_num == collision.collision_case_num,
                    TarLocation.revision == 0,
                ) \
                .one_or_none()
            details = db.session.query(TarAdditionalCollisionDetails) \
                .filter(
                    TarAdditionalCollisionDetails.collision_case_num == collision.collision_case_num,
                    TarAdditionalCollisionDetails.revision == 0,
                ) \
                .one_or_none()
            agency = db.session.query(Agency) \
                .filter(Agency.id == collision.prime_file_vjur) \
                .one_or_none()
            user = db.session.query(User) \
                .filter(User.user_guid == collision.completed_by_id) \
                .one_or_none()

        args['submission'] = submission
        args['collision'] = collision
        args['collision_location'] = location
        args['collision_details'] = details
        args['agency'] = agency
        args['officer'] = user
        return True, args
    except Exception as e:
        logging.exception(e)
        args['error'] = {
            'error_code': ErrorCode.E03,
            'error_details': str(e),
            'event_id': submission_id,
            'event_type': 'mv6020',
            'func': get_mv6020_data,
        }
        return False, args


def update_mv6020_status_processing(**args) -> tuple:
    if args.get('event_status') == 'sent':
        return True, args
    return _update_mv6020_status(args, 'processing')


def update_mv6020_status_sent(**args) -> tuple:
    if args.get('event_status') == 'sent':
        return True, args
    return _update_mv6020_status(args, 'sent')


def _update_mv6020_status(args, status):
    application = args.get('app')
    db = args.get('db')
    submission_event_id = args.get('submission_event_id')
    try:
        with application.app_context():
            event = db.session.query(SubmissionEvent) \
                .filter(
                    SubmissionEvent.submission_event_id == submission_event_id,
                    SubmissionEvent.destination == 'ODW',
                ) \
                .one()
            event.status = status
            db.session.commit()
        args.setdefault('MV6020', {})['status'] = status
        args['event_status'] = status
        return True, args
    except Exception as e:
        logging.exception(e)
        args['error'] = {
            'error_code': ErrorCode.E03,
            'error_details': str(e),
            'event_id': args.get('submission_id'),
            'event_type': 'mv6020',
            'func': _update_mv6020_status,
        }
        return False, args


def send_mv6020_to_odw(**args) -> tuple:
    if args.get('event_status') == 'sent':
        return True, args
    return ride_actions.mv6020_event(**args)


def handle_mv6020_delivery_failure(**args) -> tuple:
    config = args.get('config')
    writer = args.get('writer')
    message = args.get('message') or {}
    retry_count = message.get('mv6020_retry_count', 0)
    try:
        retry_count = max(0, int(retry_count))
    except (TypeError, ValueError):
        retry_count = 0

    error = args.get('error') or {}
    retryable = error.get('retryable', False)
    if retryable and retry_count < config.MV6020_ODW_MAX_RETRIES:
        retry_count += 1
        message['mv6020_retry_count'] = retry_count
        message['queue_name'] = config.MV6020_ODW_HOLD_QUEUE
        status = 'retrying'
        queue_name = config.MV6020_ODW_HOLD_QUEUE
    else:
        message['mv6020_retry_count'] = retry_count
        message['queue_name'] = config.MV6020_ODW_FAIL_QUEUE_PERS
        status = 'error'
        queue_name = config.MV6020_ODW_FAIL_QUEUE_PERS

    args['message'] = message
    status_updated, args = _update_mv6020_status(args, status)
    if not status_updated:
        return False, args
    args['message'] = message
    payload = __import__('python.form_handler.message', fromlist=['encode_message']).encode_message(
        message,
        config.ENCRYPT_KEY,
    )
    if not writer.publish_confirmed(queue_name, payload):
        args['error'] = {
            'error_code': ErrorCode.E03,
            'error_details': f'unable to write to RabbitMQ {queue_name} queue',
            'event_id': args.get('submission_id'),
            'event_type': 'mv6020',
            'func': handle_mv6020_delivery_failure,
        }
        return False, args
    return True, args
