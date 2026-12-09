"""Posts notifications to a Discord channel through an incoming webhook.

Off until the PV_BOT_DISCORD_WEBHOOK secret is set. `[sinks.discord] levels` picks
which notification levels are posted.
"""
import json
import os
import urllib.request

from . import Sink, register

MAX_MESSAGE = 1900   # Discord rejects content over 2000 characters


def chunks(note):
    """The note as messages Discord accepts, split between lines."""
    text = note.text if not note.url else f"{note.text}\n<{note.url}>"
    part = ""
    for line in text.splitlines():
        line = line[:MAX_MESSAGE]
        if part and len(part) + len(line) + 1 > MAX_MESSAGE:
            yield part
            part = ""
        part = f"{part}\n{line}" if part else line
    if part:
        yield part


@register
class DiscordSink(Sink):
    name = "discord"

    def send(self, notifications, report, options):
        webhook = os.environ.get("PV_BOT_DISCORD_WEBHOOK")
        levels = options.get("levels", ["attention"])
        wanted = [note for note in notifications if note.level in levels]
        if not webhook or not wanted:
            return
        for text in (part for note in wanted for part in chunks(note)):
            body = json.dumps({"content": text, "allowed_mentions": {"parse": []}})
            request = urllib.request.Request(webhook, data=body.encode(), method="POST",
                                             headers={"Content-Type": "application/json",
                                                      "User-Agent": "provenance-bot"})
            with urllib.request.urlopen(request, timeout=30):
                pass
