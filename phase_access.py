"""Who may use the site on BeautyFast.

BeautyFast signs users in and passes their identity in the X-User-Email header.

Roles
  admin   method owner: everything (Manage data: plan, prepare, upload, library, naming, cloud, Nexus)
  viewer  read-only: Guide and Analyze (experiment list, maps, report, Word download)
  (none)  blocked

Settings (environment variables, comma-separated emails):
  PHASE_ADMINS   default "fung.k.1@pg.com"
  PHASE_VIEWERS  default "*" = every signed-in P&G user can view and analyze; "" = only admins;
                 or a list of emails.
Running locally (loopback request, no proxy headers) is treated as admin.
"""
import os

from flask import jsonify, request

# Everything a viewer may do. Any other route is for admins only.
VIEWER_GET = {"/", "/api/me", "/api/experiments", "/api/export/modeling", "/api/sets", "/api/sets/perf/analysis"}
VIEWER_GET_PREFIXES = ("/api/experiment/",)
VIEWER_POST = {"/api/factors", "/api/report", "/api/report/docx", "/api/difference", "/api/next"}


def _emails(value):
    return {e.strip().lower() for e in (value or "").split(",") if e.strip()}


def current_email():
    return (request.headers.get("X-User-Email") or "").strip().lower()


def _is_local():
    proxied = request.headers.get("X-Forwarded-For") or request.headers.get("X-Forwarded-Prefix")
    return request.remote_addr in ("127.0.0.1", "::1") and not proxied


def current_role():
    email = current_email()
    if not email:
        return "admin" if _is_local() else None
    if email in _emails(os.environ.get("PHASE_ADMINS", "fung.k.1@pg.com")):
        return "admin"
    viewers = os.environ.get("PHASE_VIEWERS", "*").strip()
    if viewers == "*" or email in _emails(viewers):
        return "viewer"
    return None


def viewer_may(method, path):
    if method in ("GET", "HEAD", "OPTIONS"):
        return path in VIEWER_GET or path.startswith(VIEWER_GET_PREFIXES)
    return method == "POST" and path in VIEWER_POST


def install(app):
    @app.before_request
    def _check_access():
        path = request.path
        if path.startswith("/static/"):
            return None
        role = current_role()
        if role == "admin":
            return None
        if role == "viewer":
            if viewer_may(request.method, path):
                return None
            return jsonify(ok=False, error="This action is limited to the method owner."), 403
        if not current_email() and path == "/":
            return "Sign-in required.", 200  # keeps platform health checks passing without exposing data
        return jsonify(ok=False, error="You do not have access to this site. Ask the owner to add you."), 403

    @app.route("/api/me")
    def api_me():
        return jsonify(email=current_email(), role=current_role())
