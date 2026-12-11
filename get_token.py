#!/usr/bin/env python3
"""
Run once in Termux so the indexer can use YOUR Google account.
No pip packages needed (standard library only).

  python get_token.py ~/storage/downloads/client_secret_XXXX.json

Then:
  gh secret set GSC_OAUTH < gsc_oauth.json && rm gsc_oauth.json
"""
import base64
import hashlib
import http.server
import json
import secrets
import sys
import threading
import urllib.parse
import urllib.request

SCOPE = "https://www.googleapis.com/auth/webmasters"
PORT = 8765
REDIRECT = f"http://localhost:{PORT}/"

if len(sys.argv) < 2:
    sys.exit("Usage: python get_token.py path/to/client_secret.json")

cfg = json.load(open(sys.argv[1]))
cfg = cfg.get("installed") or cfg.get("web") or cfg
client_id, client_secret = cfg["client_id"], cfg["client_secret"]

verifier = secrets.token_urlsafe(64)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
state = secrets.token_urlsafe(16)

auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
    "client_id": client_id, "redirect_uri": REDIRECT, "response_type": "code",
    "scope": SCOPE, "access_type": "offline", "prompt": "consent",
    "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
})

result = {}


def take(url_or_query):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url_or_query).query or url_or_query)
    if "error" in q:
        result["error"] = q["error"][0]
    elif "code" in q:
        if q.get("state", [""])[0] != state:
            result["error"] = "state mismatch (use the newest link)"
        else:
            result["code"] = q["code"][0]


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        take(self.path)
        ok = "code" in result
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        msg = "Done! Go back to Termux and press Enter." if ok else "Something went wrong — check Termux."
        self.wfile.write(f"<h2 style='font-family:sans-serif'>{msg}</h2>".encode())
        if ok:
            print("\n>> Got the code from the browser. Press Enter in Termux.")

    def log_message(self, *a):
        pass


srv = http.server.HTTPServer(("127.0.0.1", PORT), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

print("\n1) Open this link in your phone browser (long-press to copy):\n")
print(auth_url)
print("\n2) Choose your Google account -> Advanced -> Go to app -> Allow.")
print("3) When the browser says Done, come back here and press Enter.")
print("   (If the browser says 'can't be reached', copy the full address from the")
print("    address bar, paste it here, then press Enter.)\n")
pasted = input("> ").strip()
if "code" not in result and pasted:
    take(pasted)
srv.shutdown()

if "code" not in result:
    sys.exit("No code received: " + result.get("error", "nothing pasted") + ". Run again.")

data = urllib.parse.urlencode({
    "code": result["code"], "client_id": client_id, "client_secret": client_secret,
    "redirect_uri": REDIRECT, "grant_type": "authorization_code", "code_verifier": verifier,
}).encode()
try:
    tok = json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", data, timeout=30))
except urllib.error.HTTPError as e:
    sys.exit("Token exchange failed: " + e.read().decode()[:300])

if not tok.get("refresh_token"):
    sys.exit("Google returned no refresh token. Run again.")

with open("gsc_oauth.json", "w") as f:
    json.dump({"client_id": client_id, "client_secret": client_secret,
               "refresh_token": tok["refresh_token"]}, f)
print("\nSaved gsc_oauth.json. Now run:\n  gh secret set GSC_OAUTH < gsc_oauth.json && rm gsc_oauth.json\n")
