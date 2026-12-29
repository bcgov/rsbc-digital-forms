import logging

from python.task_scheduler.config import Config
from python.task_scheduler.dbfuncs import query_pending_mv6020_events, update_mv6020_event_status
from python.task_scheduler.eventqueuefuncs import record_queue_error
from python.task_scheduler.rabbitmq import RabbitMQ


def process_pending_mv6020_events(app, db):
    """Publish pending original-MV6020 ODW destination events."""
    logging.verbose("process_pending_mv6020_events() invoked")
    try:
        statusval, errmsg, all_events = query_pending_mv6020_events(app, db)
        if not statusval:
            if errmsg == "No pending MV6020 ODW events found":
                logging.info(errmsg)
                return True
            raise Exception(errmsg)

        writer = RabbitMQ(Config())
        for event in all_events:
            try:
                queued, queue_err = add_to_mv6020_queue(app, writer, event)
                if not queued:
                    logging.error(queue_err)
                    continue

                updated, update_err = update_mv6020_event_status(
                    app,
                    db,
                    event['submission_event_id'],
                    'queued',
                )
                if not updated:
                    logging.error(update_err)
            except Exception as e:
                logging.error(e, exc_info=True)
    except Exception as e:
        logging.error(e, exc_info=True)
        return False
    return True


def add_to_mv6020_queue(app, writer, message):
    from python.task_scheduler.message import encode_message
    import json

    try:
        logging.verbose('add_to_mv6020_queue(): {}'.format(json.dumps(message)))
        if not writer.publish_confirmed(Config.MV6020_ODW_WATCH_QUEUE, encode_message(message, Config.ENCRYPT_KEY)):
            record_queue_error(
                app,
                message,
                add_to_mv6020_queue,
                'unable to write to RabbitMQ MV6020 ODW queue',
            )
            return False, 'unable to write to RabbitMQ MV6020 ODW queue'
    except Exception as e:
        logging.error(e, exc_info=True)
        return False, str(e)
    return True, ''
