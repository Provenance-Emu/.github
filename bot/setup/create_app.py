#!/usr/bin/env python3
"""One-time setup of the Provenance Bot GitHub App, run by an organization owner.

    python3 bot/setup/create_app.py            # create the app, store its id and key
    python3 bot/setup/create_app.py --settings # organization Actions settings only
    python3 bot/setup/create_app.py --verify   # report what exists; contains no secrets

Creating uses GitHub's app-manifest flow: a browser page opens with the app's name and
permissions filled in, you press "Create GitHub App", and GitHub hands this script the
new app's id and private key. The key goes straight into the PV_BOT_PRIVATE_KEY
organization secret; it is never printed or written to disk.

Needs `gh` signed in with the admin:org scope: gh auth refresh -h github.com -s admin:org
"""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import html
import json
import secrets
import subprocess
import sys
from urllib.parse import parse_qs, urlparse
import urllib.request
import webbrowser

ORG = "Provenance-Emu"
PERMISSIONS = {"actions": "write", "checks": "read", "statuses": "read", "contents": "write", "issues": "write",
               "metadata": "read", "pull_requests": "write", "workflows": "write"}
HOMEPAGE = "https://provenance-emu.com"


def gh(*args, stdin=None, check=True):
    result = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"gh {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return result


def require_admin():
    if gh("api", f"orgs/{ORG}/actions/secrets/public-key", check=False).returncode:
        sys.exit("gh cannot manage organization secrets. Run: gh auth refresh -h github.com -s admin:org")


def existing_app():
    slugs = gh("api", f"orgs/{ORG}/installations", "--paginate", "--jq",
               '.installations[] | select(.app_slug|test("provenance")) | .app_slug').stdout.split()
    return slugs[0] if slugs else None


def create(name):
    state = secrets.token_urlsafe(24)
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                manifest = {"name": name, "url": HOMEPAGE, "public": False, "default_events": [],
                            "hook_attributes": {"url": HOMEPAGE, "active": False},
                            "redirect_url": f"http://127.0.0.1:{self.server.server_port}/created",
                            "default_permissions": PERMISSIONS}
                self.reply(f"""<form id=f method=post action="https://github.com/organizations/{ORG}/settings/apps/new?state={state}">
<input type=hidden name=manifest value="{html.escape(json.dumps(manifest))}"></form>
<script>document.getElementById('f').submit()</script>""")
            elif url.path == "/created":
                query = parse_qs(url.query)
                if query.get("state") != [state] or "code" not in query:
                    self.reply("State mismatch; nothing was stored.", 400)
                    return
                result["code"] = query["code"][0]
                self.reply("App created. Return to the terminal.")
            else:
                self.reply("Not found", 404)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Opening {address} - press 'Create GitHub App' on the GitHub page that follows.")
    webbrowser.open(address)
    while "code" not in result:
        server.handle_request()
    server.server_close()

    request = urllib.request.Request(f"https://api.github.com/app-manifests/{result['code']}/conversions", method="POST",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "provenance-bot-setup"})
    with urllib.request.urlopen(request, timeout=30) as response:
        app = json.load(response)
    gh("secret", "set", "PV_BOT_PRIVATE_KEY", "--org", ORG, "--visibility", "all", stdin=app["pem"])
    gh("variable", "set", "PV_BOT_APP_ID", "--org", ORG, "--visibility", "all", "--body", str(app["id"]))
    print(f"Created {app['slug']} (App ID {app['id']}). Stored PV_BOT_APP_ID and PV_BOT_PRIVATE_KEY.")
    install = f"https://github.com/apps/{app['slug']}/installations/new"
    print(f"Now install it on {ORG} with All repositories: {install}")
    webbrowser.open(install)


def settings():
    gh("api", "-X", "PUT", f"orgs/{ORG}/actions/permissions/workflow", "-F", "can_approve_pull_request_reviews=true")
    print("Actions may create and approve pull requests.")
    approval = gh("api", "-X", "PUT", f"orgs/{ORG}/actions/permissions/fork-pr-contributor-approval",
                  "-f", "approval_policy=first_time_contributors_new_to_github", check=False)
    print("Fork pull requests: approval for first-time contributors new to GitHub." if not approval.returncode else
          f"Could not set fork approval through the API ({approval.stderr.strip()}); set it at "
          f"https://github.com/organizations/{ORG}/settings/actions")
    allowed = json.loads(gh("api", f"orgs/{ORG}/actions/permissions").stdout).get("allowed_actions")
    if allowed == "selected":
        print("Allowed actions are restricted: also allow actions/*, anthropics/*, peter-evans/* and openai/*.")


def verify():
    slug = existing_app()
    if not slug:
        print("No Provenance app is installed on the organization.")
        return
    print(gh("api", f"orgs/{ORG}/installations", "--paginate", "--jq",
             '.installations[] | select(.app_slug|test("provenance")) | {app_slug, app_id, repository_selection}').stdout.strip())
    print(gh("api", f"users/{slug}%5Bbot%5D", "--jq", "{login, id}").stdout.strip())
    for kind, pattern in (("variable", "PV_BOT"), ("secret", "PV_BOT|CLAUDE_CODE|OPENAI")):
        listing = gh(kind, "list", "--org", ORG, "--json", "name", "--jq", ".[].name").stdout.split()
        print(f"{kind}s: {', '.join(n for n in listing if any(p in n for p in pattern.split('|'))) or 'none'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", default="Provenance Bot")
    parser.add_argument("--settings", action="store_true")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    require_admin()
    if args.verify:
        verify()
    elif args.settings:
        settings()
    elif existing_app():
        sys.exit(f"{existing_app()} is already installed; not creating a second app.")
    else:
        create(args.name)


if __name__ == "__main__":
    main()
