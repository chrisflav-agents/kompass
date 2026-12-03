# ruff: noqa F821

DJANGO_LOG_LEVEL = get_var("logging", "django_level", default="INFO")
ROOT_LOG_LEVEL = get_var("logging", "level", default="INFO")
LOG_ERROR_TO_EMAIL = get_var("logging", "email_admins", default=False)
LOG_EMAIL_BACKEND = (
    EMAIL_BACKEND if LOG_ERROR_TO_EMAIL else "django.core.mail.backends.console.EmailBackend"
)
LOG_ERROR_INCLUDE_HTML = get_var("logging", "error_report_include_html", default=False)
# The worker mails its errors directly: queued as a celery task, the report about a failing
# mail would fail along with it. See jdav_web/task_errors.py.
LOG_WORKER_EMAIL_BACKEND = (
    "django.core.mail.backends.smtp.EmailBackend"
    if LOG_EMAIL_BACKEND == "djcelery_email.backends.CeleryEmailBackend"
    else LOG_EMAIL_BACKEND
)
# Seconds in which the worker mails the same error at most once.
LOG_ERROR_MAIL_INTERVAL = get_var("logging", "error_mail_interval", default=600)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "require_debug_false": {
            "()": "django.utils.log.RequireDebugFalse",
        },
        "require_debug_true": {
            "()": "django.utils.log.RequireDebugTrue",
        },
        "throttle": {
            "()": "jdav_web.task_errors.Throttle",
        },
    },
    "formatters": {
        "simple": {
            "format": "[{asctime}: {levelname}/{name}] {message}",
            "style": "{",
        },
        "verbose": {
            "format": "[{asctime}: {levelname}/{name}] {pathname}:{lineno} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
        "console_verbose": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "level": "ERROR",
        },
        "mail_admins": {
            "level": "ERROR",
            "class": "django.utils.log.AdminEmailHandler",
            "email_backend": LOG_EMAIL_BACKEND,
            "include_html": LOG_ERROR_INCLUDE_HTML,
            "filters": ["require_debug_false"],
        },
        "mail_admins_worker": {
            "level": "ERROR",
            "class": "django.utils.log.AdminEmailHandler",
            "email_backend": LOG_WORKER_EMAIL_BACKEND,
            "include_html": LOG_ERROR_INCLUDE_HTML,
            "filters": ["require_debug_false", "throttle"],
        },
    },
    "root": {
        "handlers": ["console"],
        "level": ROOT_LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console", "mail_admins"],
            "level": DJANGO_LOG_LEVEL,
            "propagate": False,
        },
        "jdav_web.celery": {
            "handlers": ["console", "mail_admins_worker"],
            "level": "ERROR",
            "propagate": False,
        },
    },
}
