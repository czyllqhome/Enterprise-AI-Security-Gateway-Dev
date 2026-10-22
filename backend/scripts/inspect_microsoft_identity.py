"""Local, interactive identity inspection only; never creates a gateway user or JWT.

Run from backend: python -m scripts.inspect_microsoft_identity
Register http://localhost:8400/api/auth/microsoft/callback as an additional Web redirect.
"""
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from app.services.microsoft_auth_service import client, digest, validate_id_token


def main():
    redirect = "http://localhost:8400/api/auth/microsoft/callback"
    app = client()
    flow = app.initiate_auth_code_flow(scopes=["email"], redirect_uri=redirect,
                                      prompt="select_account", response_mode="query")
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # The default HTTP handler logs authorization query strings.

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != "/api/auth/microsoft/callback":
                self.send_error(404)
                return
            params = {key: values[0] for key, values in parse_qs(url.query).items()}
            if params.get("state") != flow["state"]:
                self.send_error(400)
                return
            try:
                token_result = app.acquire_token_by_auth_code_flow(flow, params)
                claims = validate_id_token(token_result["id_token"], digest(flow["nonce"]))
                result.update(tenant_id=claims["tid"], object_id=claims["oid"])
                body = b"Identity verified. Return to the local terminal. No gateway access has been granted."
                status = 200
            except Exception:
                result["error"] = True
                body = b"Identity verification failed. Close this page and retry."
                status = 400
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 8400), Handler) as server:
        server.timeout = 1
        print("Opening Microsoft sign-in. This utility only displays a verified identity; it does not authorize access.")
        webbrowser.open(flow["auth_uri"])
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result or result.get("error"):
        raise SystemExit("Identity verification failed or timed out. No identity was saved.")
    print("Tenant ID:", result["tenant_id"])
    print("Object ID:", result["object_id"])


if __name__ == "__main__":
    main()
