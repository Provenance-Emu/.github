"""Labels new issues and pull requests by rule."""
import re

from ..model import AddLabels
from . import Plugin, register

FIELDS = {"title": lambda item: item.title, "body": lambda item: item.body,
          "branch": lambda item: getattr(item, "head_ref", "")}


@register
class Labels(Plugin):
    """Adds labels to new, unlabeled issues and pull requests that match a rule.

    A rule is `{ label, pattern, fields = ["title", "body"], on = ["issue"] }`; `pattern`
    is a regular expression. Only a new item with no labels at all is touched. Removing
    every label from one inside `max_age_hours` lets the rules apply again.
    """
    name = "labels"
    DEFAULTS = {"rules": [], "max_age_hours": 72, "fallback": {}}

    def _labels(self, item, ctx):
        options = ctx.options
        if item.labels or (item.kind == "issue" and item.author.endswith("[bot]")):
            return
        if ctx.minutes_since(item.created_at) > options["max_age_hours"] * 60:
            return
        found = []
        for rule in options["rules"]:
            if item.kind not in rule.get("on", ["issue"]):
                continue
            text = "\n".join(FIELDS[name](item) for name in rule.get("fields", ["title", "body"]))
            if re.search(rule["pattern"], text) and rule["label"] not in found:
                found.append(rule["label"])
        fallback = options["fallback"].get(item.kind)
        if not found and fallback:
            found.append(fallback)
        if found:
            yield AddLabels(item.repo, item.number, tuple(found))

    pull_request = _labels
    issue = _labels
