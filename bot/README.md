# Provenance Bot

Keeps the Provenance-Emu repositories moving without a person watching: labels new
issues, re-runs jobs the runner dropped, brings automation pull requests up to date, has
Claude fix their failing checks and review findings, merges them when green, and reports
what is left for a person.

It runs in GitHub Actions as the **Provenance Bot** GitHub App, so what it opens and
pushes starts CI like a person's work does.

## How it runs

[`bot.yml`](../.github/workflows/bot.yml) runs `python3 -m pvbot run` every 15 minutes
over the repositories in [`config.toml`](config.toml). No repository needs a file of its
own. A repository that wants an answer within seconds copies
[`templates/provenance-bot.yml`](templates/provenance-bot.yml) into its workflows.

**It only lists what it would do until the organization variable `PV_BOT_MODE` is
`live`.** Each run's job summary shows the list. To try one repository or one pull
request, run the workflow by hand (the `live` box is off by default), or locally:

```bash
cd bot
GH_TOKEN=$(gh auth token) python3 -m pvbot run --repo SkinKit            # dry run
GH_TOKEN=$(gh auth token) python3 -m pvbot run --repo SkinKit --number 215 --only automerge
python3 -m pvbot plugins
```

## Plugins

A sweep first asks, in one cheap query, which repositories have an open pull request or
a recently updated issue. It reads only those in full (up to 30 pull requests and 20
issues each) and shows them to every plugin, in the order `config.toml` lists them.

| Plugin | What it does |
|---|---|
| `labels` | Labels new issues and pull requests that have no label yet, by regular-expression rules. |
| `ci_retry` | Re-runs failed jobs once when they never got a runner or the workflow failed to start. |
| `update_branch` | Merges the base branch into a managed pull request when being behind is the last blocker. |
| `agent_fix` | Starts [`bot-agent-fix.yml`](../.github/workflows/bot-agent-fix.yml) (Claude) on a managed pull request with failing checks or open review threads: once per commit, twice per pull request, then it asks for a person. |
| `automerge` | Merges a managed pull request when checks pass, nothing is open in review and the newest commit is 10 minutes old. |
| `digest` | Daily: lists pull requests that fail, conflict or wait for approval. Runs only when named (`--only digest`). |

A **managed** pull request is one the bot may change without being asked
(`[bot.managed]`): opened by an automation account on an automation branch (`deps/*`,
`bot/*`, ...), or given the `automerge` label by a maintainer. Forks and drafts never
are. A label in `hold_labels` stops every plugin.

Safety rules built in:

- Branch protection still applies to the bot. A pull request that needs an approval waits.
- A pull request an agent pushed to gets the `agent-fixed` label and is **not** merged
  or updated automatically (`merge_agent_fixed`), so a person reads what the agent did.
- Only review threads started by organization members or the review bots start an agent.
- The agent works with a read-only token. A separate step checks its commits and pushes
  them, without force, with a token that cannot change workflow files.
- Just before a merge the pull request is read again and the plugin asked again.
- A pull request with more labels or review threads than one page holds is left alone,
  and private repositories are refused unless `allow_private` is set: job summaries here
  are public.
- Repositories that call `bot.yml` always run the bot from `main`.
- A run carries out at most 80 actions.

## Adding a plugin

Add a file to `pvbot/plugins/` (or to a folder named in `plugin_paths`):

```python
from ..model import AddLabels
from . import Plugin, register

@register
class Welcome(Plugin):
    """Marks first issues."""          # first line shows in `pvbot plugins`
    name = "welcome"
    DEFAULTS = {"label": "first-issue"}

    def issue(self, issue, ctx):
        if not issue.labels:
            yield AddLabels(issue.repo, issue.number, (ctx.options["label"],))
```

Then add `[plugins.welcome]` to `config.toml` where it should run in the order. A plugin
implements any of `pull_request`, `issue`, `repository` and `organization`, and returns
actions from [`pvbot/model.py`](pvbot/model.py); it never calls GitHub to change
something. That keeps dry runs honest and plugins testable with plain data
([`tests/test_pvbot.py`](tests/test_pvbot.py)). A plugin sees the same state again 15
minutes later, so it must check before asking twice: labels, the head commit, or a hidden
`marker()` in one of the bot's own comments.

A new kind of action is a dataclass in `model.py` and a `case` in `Engine.apply`.

## Sending messages elsewhere

Plugins return `Notify(repo, text, level)`; sinks in `pvbot/sinks/` deliver them. `summary`
writes the job summary. `discord` posts `attention` messages to a channel once the
`PV_BOT_DISCORD_WEBHOOK` organization secret holds a webhook URL. A new destination is
one file with a `send(notifications, report, options)` method.

Taking commands *from* Discord (or any chat) needs something that is always listening,
which Actions is not: a small relay that turns a command into a `workflow_dispatch` of
`bot.yml` with `repository`, `number` and `only`.

## Setup

One time, by an organization owner. The key is never printed or written to disk.

```bash
gh auth refresh -h github.com -s admin:org
python3 bot/setup/create_app.py              # press "Create GitHub App", then install on all repositories
python3 bot/setup/create_app.py --settings   # Actions may open pull requests; fork approval policy
claude setup-token                           # then: gh secret set CLAUDE_CODE_OAUTH_TOKEN --org Provenance-Emu --visibility all
python3 bot/setup/create_app.py --verify
gh variable set PV_BOT_MODE --org Provenance-Emu --visibility all --body live   # when the dry runs look right
```
