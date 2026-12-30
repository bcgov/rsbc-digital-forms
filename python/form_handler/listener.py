from python.common.verbose_logging import VERBOSE_LEVEL_NUM, verbose
from python.form_handler.config import Config
import python.form_handler.helper as helper
import python.form_handler.business as business
from python.form_handler.rabbitmq import RabbitMQ
from python.form_handler.message import decode_message
import logging
import logging.config
import json
import pika

from python.form_handler.helper import get_storage_ref_event_type,get_event_status

from flask import Flask
from python.common.models import db

logging.addLevelName(VERBOSE_LEVEL_NUM, 'VERBOSE')
logging.verbose = verbose
logging.config.dictConfig(Config.LOGGING)

application = Flask(__name__)
application.config['SECRET_KEY'] = Config.FLASK_SECRET_KEY
application.config['SQLALCHEMY_DATABASE_URI'] = Config.DATABASE_URI
application.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
application.config["SQLALCHEMY_ECHO"] = False

db.init_app(application)



class Listener:
    """
        This listener watches the RabbitMQ WATCH_QUEUE defined in the
        Config.  When a message appears in the queue the Listener:
         - invokes callback(),
         - invokes middleware to determine the appropriate event
    """
    def __init__(self, config, rabbit_writer, rabbit_listener):
        self.config = config
        self.listener = rabbit_listener
        self.writer = rabbit_writer
        logging.warning('*** form verifier initialized  ***')

    def main(self):
        """
            Start listening for messages on the WATCH_QUEUE
            when a message arrives invoke the callback()
        """
        while True:
            self.listener.consume_queues({
                self.config.STORAGE_WATCH_QUEUE: self.callback,
                self.config.OFFLINE_SUBMISSION_WATCH_QUEUE: self.offline_submission_callback,
                getattr(self.config, 'MV6020_ODW_WATCH_QUEUE', 'df-mv6020-events'): self.mv6020_callback,
            })

    def callback(self, ch, method, properties, body):
        try:
            # convert body (in bytes) to string
            message_dict = decode_message(body, self.config.ENCRYPT_KEY)
            logging.debug('message_dict: {}'.format(message_dict))
            # DONE: Get event type by querying db
            message_dict['event_type'],event_id_val = get_storage_ref_event_type(message_dict,application,db,Config.EVENT_TYPES)
            logging.info('event id: {} - type: {}'.format(event_id_val, message_dict['event_type']))
            event_status_val = get_event_status(application, db, message_dict['event_type'],event_id_val)
            logging.info('event status: {}'.format(event_status_val))
            # DONE: Pass event type and event to middle logic
            logging.debug("callback() invoked: {}".format(json.dumps(message_dict)))
            helper.middle_logic(helper.get_listeners(business.process_incoming_form(), message_dict['event_type']),
                            message=message_dict,
                            config=self.config,
                            writer=self.writer,
                            app=application,
                            db=db)

            # Regardless of whether the process above follows the happy path or not,
            # we need to acknowledge receipt of the message to RabbitMQ below. This
            # acknowledgement deletes it from the queue. The logic above
            # must have saved / handled the message before we get here.
        except Exception as e:
            logging.error(e)

        ch.basic_ack(delivery_tag=method.delivery_tag)

    def mv6020_callback(self, ch, method, properties, body):
        message_dict = None
        try:
            message_dict = decode_message(body, self.config.ENCRYPT_KEY)
            message_dict['event_type'] = 'mv6020'
            logging.info('MV6020 ODW submission: {}'.format(message_dict))
            helper.middle_logic(
                business.process_incoming_mv6020(),
                message=message_dict,
                config=self.config,
                writer=self.writer,
                app=application,
                db=db,
            )
        except Exception:
            logging.exception('Error processing MV6020 ODW message')
            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
            return

        ch.basic_ack(delivery_tag=method.delivery_tag)

    def offline_submission_callback(self, ch, method, properties, body):
        message_dict = None
        try:
            message_dict = decode_message(body, self.config.ENCRYPT_KEY)
            logging.debug('offline submission message: {}'.format(message_dict))
            helper.middle_logic(
                business.process_incoming_offline_submissions(),
                message=message_dict,
                config=self.config,
                writer=self.writer,
                app=application,
                db=db,
            )
        except Exception:
            logging.exception('Error processing offline submission message')
            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
            return

        ch.basic_ack(delivery_tag=method.delivery_tag)


class DFListener:
    def __init__(self):
        hostname='amqp://admin:password@rabbitmq:5672'
        print('changed1')
        print(' [*] Connecting to rabbitmq on {}'.format(hostname))
        credentials = pika.PlainCredentials('admin', 'password')
        connection = pika.BlockingConnection(pika.ConnectionParameters(
                host='host.docker.internal',port=5672,credentials=credentials))
        channel = connection.channel()
        channel.exchange_declare(exchange='amq.direct', exchange_type='direct', durable=True)
        # result = channel.queue_declare(exclusive=False, queue='dfevents', durable=True)
        # queue_name = result.method.queue
        channel.queue_bind(exchange='amq.direct',queue='df-storage-events')      
        channel.basic_qos(prefetch_count=1)
        print('this is the queue name: {}'.format('dfevents'))
        channel.basic_consume(on_message_callback=self.callback,queue='df-storage-events',auto_ack=False)
        # print(' [*] Waiting for logs. To exit press CTRL+C')
        # channel.start_consuming()
        self.channel=channel

    @staticmethod
    def callback(ch, method, properties, body):
        print(body)
        ch.basic_ack(delivery_tag=method.delivery_tag)

    
    def consume(self):
        """
            Start listening for messages on the WATCH_QUEUE
            when a message arrives invoke the callback()
        """
        print(' [*] Waiting for logs. To exit press CTRL+C')
        self.channel.start_consuming()


if __name__ == "__main__":
    # DFListener().consume()
    Listener(
        Config(),
        RabbitMQ(Config()),
        RabbitMQ(Config())
    ).main()
