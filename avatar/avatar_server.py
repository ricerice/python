import functools
import http.server
import os
import socketserver

AVATAR_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = 8765


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        super().end_headers()

    def log_message(self, format, *args):
        # コンソールが流れないようアクセスログは抑制
        pass


def main():
    handler = functools.partial(QuietHandler, directory=AVATAR_DIR)
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", PORT), handler) as httpd:
        print(f"Avatar server running at http://127.0.0.1:{PORT}/")
        httpd.serve_forever()


if __name__ == "__main__":
    main()