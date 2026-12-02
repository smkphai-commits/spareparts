from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket

BASE = Path(__file__).resolve().parent
CERT = BASE / '.https' / 'SMK-Local-CA.crt'
PORT = 8508


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return 'localhost'

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ('/', '/index.html'):
            ip = local_ip()
            body = f'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>SMK Certificate Setup</title>
<style>body{{font-family:Arial,sans-serif;margin:24px;line-height:1.5}} .box{{max-width:600px;margin:auto;border:1px solid #ddd;border-radius:12px;padding:22px}} a.btn{{display:inline-block;padding:12px 18px;background:#1565c0;color:#fff;text-decoration:none;border-radius:8px}} code{{background:#f2f2f2;padding:3px 6px;border-radius:4px}}</style></head>
<body><div class="box"><h2>SMK Digital Checklist</h2><h3>Android HTTPS Certificate</h3>
<p>Download the <b>SMK Local CA</b> certificate to remove the HTTPS trust warning on this Android device.</p>
<p><a class="btn" href="/SMK-Local-CA.crt">Download SMK-Local-CA.crt</a></p>
<p>After downloading, open the certificate and follow Android's instructions to install it as a trusted <b>CA certificate</b>. Device menus vary by Android version.</p>
<p>Then reopen Chrome and visit <code>https://{ip}:8502</code>.</p>
<hr><p><b>Server:</b> {ip}<br><b>Certificate server:</b> http://{ip}:{PORT}</p>
</div></body></html>'''.encode()
            self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body); return
        if self.path == '/SMK-Local-CA.crt':
            if not CERT.exists(): self.send_error(404, 'Certificate not found'); return
            data = CERT.read_bytes()
            self.send_response(200); self.send_header('Content-Type','application/x-x509-ca-cert'); self.send_header('Content-Disposition','attachment; filename="SMK-Local-CA.crt"'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
        self.send_error(404)
    def log_message(self, fmt, *args):
        pass

if __name__ == '__main__':
    print(f'SMK Android certificate download: http://0.0.0.0:{PORT}')
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()
