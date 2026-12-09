"""Writes the run's results to the GitHub Actions job summary."""
import os

from . import Sink, register


@register
class SummarySink(Sink):
    name = "summary"

    def send(self, notifications, report, options):
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if not path:
            return
        lines = []
        for title, entries in (("Done", report.done), ("Planned (dry run)", report.planned),
                               ("Skipped", report.skipped),
                               ("Errors", report.errors)):
            if entries:
                lines += [f"### {title}", *(f"- {entry}" for entry in entries), ""]
        for note in notifications:
            lines += [note.text, ""]
        with open(path, "a", encoding="utf-8") as summary:
            summary.write("\n".join(lines or ["Nothing to do."]) + "\n")
