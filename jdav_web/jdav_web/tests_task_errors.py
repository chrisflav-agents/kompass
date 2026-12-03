import logging
from types import SimpleNamespace
from unittest.mock import patch

from celery import shared_task
from celery.signals import after_setup_logger
from django.core import mail
from django.test import override_settings
from django.test import SimpleTestCase

from jdav_web import task_errors
from jdav_web.task_errors import describe_arguments
from jdav_web.task_errors import InFinalTaskAttempt
from jdav_web.task_errors import Throttle


@shared_task
def failing_task(*args, **kwargs):
    raise RuntimeError("the mail server is down")


def record(name="members.tasks", msg="Could not send %s.", throttle_key=None):
    rec = logging.LogRecord(name, logging.ERROR, __file__, 1, msg, ("x",), None)
    if throttle_key is not None:
        rec.throttle_key = throttle_key
    return rec


def running_task(retries=0, max_retries=3, autoretry_for=(), called_directly=False):
    return SimpleNamespace(
        request=SimpleNamespace(retries=retries, called_directly=called_directly),
        max_retries=max_retries,
        autoretry_for=autoretry_for,
    )


class DescribeArgumentsTestCase(SimpleTestCase):
    def test_shows_numbers_and_hides_everything_else(self):
        self.assertEqual(
            describe_arguments([1, 2.5, True, None, "a@b.de", [{"to": "a@b.de"}]]),
            "[1, 2.5, True, None, <str>, <list>]",
        )

    def test_keyword_arguments(self):
        self.assertEqual(describe_arguments({"pk": 3, "body": "hi"}), "{pk=3, body=<str>}")

    def test_no_arguments(self):
        self.assertEqual(describe_arguments(None), "[]")


class ReportTaskFailureTestCase(SimpleTestCase):
    def test_failed_task_is_logged_with_traceback_and_without_contents(self):
        with self.assertLogs("jdav_web.celery", level="ERROR") as logs:
            result = failing_task.apply(args=[7, "secret@example.org"], kwargs={"text": "hello"})
        self.assertTrue(result.failed())
        (rec,) = logs.records
        message = rec.getMessage()
        self.assertIn(failing_task.name, message)
        self.assertIn("RuntimeError('the mail server is down')", message)
        self.assertIn("args: [7, <str>], kwargs: {text=<str>}", message)
        self.assertNotIn("secret@example.org", message)
        self.assertNotIn("hello", message)
        self.assertIs(rec.exc_info[0], RuntimeError)
        self.assertIsNotNone(rec.exc_info[2])
        self.assertEqual(rec.throttle_key, ("task_failure", failing_task.name, "RuntimeError"))

    @override_settings(ADMINS=[("Admin", "admin@localhost")])
    def test_failure_is_mailed_to_admins(self):
        handler = logging.getHandlerByName("mail_admins_worker")
        for throttle in handler.filters:
            if isinstance(throttle, Throttle):
                throttle.last_sent.clear()
        backend = "django.core.mail.backends.locmem.EmailBackend"
        console = logging.getHandlerByName("console")
        with (
            patch.object(handler, "email_backend", backend),
            patch.object(console, "level", logging.CRITICAL + 1),
        ):
            failing_task.apply()
            failing_task.apply()
        # The second failure of the same kind falls within the throttle interval.
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(failing_task.name, mail.outbox[0].subject)
        self.assertIn("Traceback", mail.outbox[0].body)
        self.assertIn("the mail server is down", mail.outbox[0].body)


class ThrottleTestCase(SimpleTestCase):
    def test_same_error_passes_once_per_interval(self):
        throttle = Throttle()
        self.assertTrue(throttle.filter(record()))
        self.assertFalse(throttle.filter(record()))
        self.assertTrue(throttle.filter(record(msg="Something else failed.")))
        self.assertTrue(throttle.filter(record(throttle_key="a")))
        self.assertFalse(throttle.filter(record(throttle_key="a")))

    @override_settings(LOG_ERROR_MAIL_INTERVAL=0)
    def test_passes_again_after_interval(self):
        throttle = Throttle()
        self.assertTrue(throttle.filter(record()))
        self.assertTrue(throttle.filter(record()))


class InFinalTaskAttemptTestCase(SimpleTestCase):
    def check(self, task, rec=None):
        with patch.object(task_errors, "current_task", task):
            return InFinalTaskAttempt().filter(rec or record())

    def test_outside_a_task(self):
        self.assertFalse(self.check(None))

    def test_task_called_directly(self):
        self.assertFalse(self.check(running_task(called_directly=True)))

    def test_celery_loggers_are_left_out(self):
        self.assertFalse(self.check(running_task(), record(name="celery.app.trace")))
        self.assertFalse(self.check(running_task(), record(name="celery")))

    def test_task_without_autoretry(self):
        self.assertTrue(self.check(running_task()))

    def test_autoretry_task_with_retries_left(self):
        self.assertFalse(self.check(running_task(retries=2, autoretry_for=(Exception,))))

    def test_autoretry_task_in_last_attempt(self):
        self.assertTrue(self.check(running_task(retries=3, autoretry_for=(Exception,))))

    def test_autoretry_task_retrying_forever(self):
        self.assertFalse(
            self.check(running_task(retries=99, max_retries=None, autoretry_for=(Exception,)))
        )


class MailHandlerTestCase(SimpleTestCase):
    def test_worker_root_logger_gets_the_handler(self):
        root = logging.Logger("root-of-a-worker")
        after_setup_logger.send(sender=None, logger=root, loglevel=logging.INFO)
        (handler,) = root.handlers
        self.assertEqual(handler.level, logging.ERROR)

    @override_settings(
        ADMINS=[("Admin", "admin@localhost")],
        LOG_WORKER_EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_error_logged_in_a_task_is_mailed(self):
        handler = task_errors.mail_handler()
        with patch.object(task_errors, "current_task", running_task()):
            handler.handle(record())
            handler.handle(record())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Could not send x.", mail.outbox[0].subject)

    @override_settings(
        ADMINS=[("Admin", "admin@localhost")],
        LOG_WORKER_EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_error_logged_outside_a_task_is_not_mailed(self):
        task_errors.mail_handler().handle(record())
        self.assertEqual(mail.outbox, [])
