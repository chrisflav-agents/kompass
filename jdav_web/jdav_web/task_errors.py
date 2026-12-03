"""
Report errors in the celery worker to the admins, the way Django reports errors in requests.

Django mails the admins about errors through the ``django`` logger, which nothing in the worker
writes to. Two things close that gap:

- `report_task_failure` logs every task that finally failed to ``jdav_web.celery``, whose
  ``mail_admins_worker`` handler mails it. Celery does not send ``task_failure`` for an attempt
  that is retried, so a task that recovers on its second attempt is not reported.
- `add_mail_handler` gives the worker's root logger the same handler, so that an error a task logs
  without failing (``logger.exception`` around one of many mails, say) is mailed too.

Both mail over SMTP directly instead of queueing the report as one more celery task: with a broken
mail setup, a queued report would fail as well and be reported in turn.
"""

import logging
import time

from celery import current_task
from celery.signals import after_setup_logger
from celery.signals import task_failure
from django.conf import settings
from django.utils.log import AdminEmailHandler
from django.utils.log import RequireDebugFalse

logger = logging.getLogger("jdav_web.celery")


def describe_arguments(arguments):
    """
    Describe a task's positional or keyword arguments without their contents.

    Numbers, booleans and ``None`` are shown as they are; they are what our tasks pass, as ids.
    Anything else only by its type: the arguments of ``djcelery_email`` are whole messages, with
    recipients and text, which do not belong in an error report.
    """

    def describe(value):
        if value is None or isinstance(value, int | float):
            return repr(value)
        return f"<{type(value).__name__}>"

    if isinstance(arguments, dict):
        return "{" + ", ".join(f"{key}={describe(value)}" for key, value in arguments.items()) + "}"
    return "[" + ", ".join(describe(value) for value in arguments or ()) + "]"


@task_failure.connect
def report_task_failure(sender=None, task_id=None, exception=None, args=None, kwargs=None, **_):
    logger.error(
        "Task %s[%s] failed: %r (args: %s, kwargs: %s)",
        sender.name,
        task_id,
        exception,
        describe_arguments(args),
        describe_arguments(kwargs),
        exc_info=(type(exception), exception, exception.__traceback__),
        extra={"throttle_key": ("task_failure", sender.name, type(exception).__name__)},
    )


class Throttle(logging.Filter):
    """
    Let the same error through at most once per ``LOG_ERROR_MAIL_INTERVAL`` seconds.

    A mailing to a few hundred members that fails for each of them fails in the same way each time;
    one mail about it is enough. Errors count as the same if they come from the same task and
    exception type, or else from the same logger and message format. The record is still written
    to the console by the other handlers.

    The memory is per process, not in the cache: when the cache is down, reports would otherwise be
    lost along with it.
    """

    def __init__(self):
        super().__init__()
        self.last_sent = {}

    def filter(self, record):
        key = getattr(record, "throttle_key", (record.name, str(record.msg)))
        now = time.monotonic()
        last = self.last_sent.get(key)
        if last is not None and now - last < settings.LOG_ERROR_MAIL_INTERVAL:
            return False
        self.last_sent[key] = now
        return True


class InFinalTaskAttempt(logging.Filter):
    """
    Let through what is logged while the worker runs a task, unless it will be retried on failure.

    Outside a task this passes nothing, so the web processes report as before. Celery's own loggers
    are left out: their report of a failure is already sent by `report_task_failure`, with more
    context. An attempt of a task with ``autoretry_for`` that still has retries left is held back
    too, since it would otherwise mail the same error once per attempt; the last attempt reports.
    """

    def filter(self, record):
        if record.name.split(".")[0] == "celery":
            return False
        if not current_task or current_task.request.called_directly:
            return False
        if getattr(current_task, "autoretry_for", ()):
            max_retries = current_task.max_retries
            return max_retries is not None and current_task.request.retries >= max_retries
        return True


def mail_handler():
    """The handler for errors logged in a task, configured like ``mail_admins_worker``."""
    handler = AdminEmailHandler(
        include_html=settings.LOG_ERROR_INCLUDE_HTML,
        email_backend=settings.LOG_WORKER_EMAIL_BACKEND,
    )
    handler.setLevel(logging.ERROR)
    handler.addFilter(RequireDebugFalse())
    handler.addFilter(InFinalTaskAttempt())
    handler.addFilter(Throttle())
    return handler


@after_setup_logger.connect
def add_mail_handler(**kwargs):
    """Celery replaces the root logger's handlers when the worker starts, so add ours after."""
    kwargs["logger"].addHandler(mail_handler())
