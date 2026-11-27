"""Stand-in for AstrBot's /cs-league/cards (card catalog with tiers) inside the isolated test network."""
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
tiers = json.load(open(sys.argv[1]))
body = json.dumps({'cards': [{'id': k, 'tier': v} for k, v in tiers.items()]}).encode()
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get('If-None-Match') == '"v1"':
            self.send_response(304); self.end_headers(); return
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('ETag', '"v1"')
        self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
HTTPServer(('0.0.0.0', 6190), H).serve_forever()
