import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from prompt_arena.providers import Provider


def test_provider_retries_a_transient_server_error():
    class FlakyHandler(BaseHTTPRequestHandler):
        attempts = 0

        def do_POST(self):
            type(self).attempts += 1
            if type(self).attempts == 1:
                self.send_error(502)
                return
            body = json.dumps({"choices": [{"message": {"content": "answer"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), FlakyHandler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        provider = Provider({
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
            "model": "test-model",
            "timeout": 2,
        })
        answer, _latency, _usage = provider.generate_messages([{"role": "user", "content": "test"}])
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)

    assert answer == "answer"
    assert FlakyHandler.attempts == 2
