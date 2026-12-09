"""Notification sinks: where `Notify` actions and the run's results are delivered.

A sink is a class with a `name`, decorated with `@register`, and one method:

    send(notifications, report, options)

`notifications` are the run's `Notify` actions. A sink that has nothing configured
(no webhook, no summary file) does nothing. Add Discord threads, Slack, email or a
status page here without touching any plugin.
"""
import importlib
import pkgutil

REGISTRY = {}


class Sink:
    name = ""

    def send(self, notifications, report, options):
        raise NotImplementedError


def register(cls):
    if cls.name in REGISTRY:
        raise ValueError(f"two sinks are named {cls.name}")
    REGISTRY[cls.name] = cls
    return cls


def load():
    for module in pkgutil.iter_modules(__path__):
        importlib.import_module(f"{__name__}.{module.name}")
    return REGISTRY
