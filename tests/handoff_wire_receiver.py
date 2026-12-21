"""Independent Anthropic wire receiver. No inference or upstream connection.

The capacity unit is serialized UTF-8 BYTES, deliberately not Loom's token
estimator or a claim about Anthropic tokenization. The installed CLI constructs
the request (including its hidden system/tools); this endpoint enforces the
whole-request limit. Accepted responses acknowledge a nonce actually received.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading


class WireReceiver:
    def __init__(self):
        self.limit = 2_000_000
        self.requests = []
        self.drop_limit_after_rejection = False

    def evaluate(self, payload):
        encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        messages = json.dumps(payload.get('messages', []), ensure_ascii=False)
        preparation = 'Create a factual continuity checkpoint' in messages
        matches = re.findall(r'WIRE_TASK:([a-f0-9]{32})', messages)
        record = {'bytes': len(encoded), 'limit': self.limit, 'payload': payload,
                  'preparation': preparation, 'accepted': False}
        self.requests.append(record)
        if len(encoded) > self.limit:
            error = {'type': 'error', 'error': {'type': 'invalid_request_error',
                'message': f'Prompt is too long: request is {len(encoded)} units '
                           f'(limit {self.limit}). A single-exchange conversation cannot be compacted.'}}
            if self.drop_limit_after_rejection:
                self.limit = 1
            return 400, error
        if preparation:
            # Explicit capability failure, not a fabricated successful summary.
            return 400, {'type': 'error', 'error': {'type': 'invalid_request_error',
                'message': 'This contract receiver does not provide summarization.'}}
        if not matches:
            return 400, {'type': 'error', 'error': {'type': 'invalid_request_error',
                'message': 'Current request nonce missing from received messages.'}}
        record['accepted'] = True
        return 200, 'WIRE_ACCEPTED:' + matches[-1]


@contextmanager
def wire_receiver():
    receiver = WireReceiver()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['content-length'])))
            if self.path.split('?')[0].endswith('/count_tokens'):
                # Separate, public test metric; never import Loom's estimator.
                body = json.dumps({'input_tokens': len(json.dumps(payload).encode('utf-8'))}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
            else:
                status, result = receiver.evaluate(payload)
                self.send_response(status)
                if status != 200:
                    body = json.dumps(result).encode()
                    self.send_header('Content-Type', 'application/json')
                else:
                    # Report the same declared byte-unit metric, rather than
                    # inventing a tiny usage count for a large real request.
                    input_units = receiver.requests[-1]['bytes']
                    output_units = len(result.encode('utf-8'))
                    message = {'id': 'msg_wire_contract', 'type': 'message', 'role': 'assistant',
                        'model': payload['model'], 'content': [], 'stop_reason': None,
                        'stop_sequence': None, 'usage': {'input_tokens': input_units, 'output_tokens': 0}}
                    events = [
                        ('message_start', {'type': 'message_start', 'message': message}),
                        ('content_block_start', {'type': 'content_block_start', 'index': 0,
                            'content_block': {'type': 'text', 'text': ''}}),
                        ('content_block_delta', {'type': 'content_block_delta', 'index': 0,
                            'delta': {'type': 'text_delta', 'text': result}}),
                        ('content_block_stop', {'type': 'content_block_stop', 'index': 0}),
                        ('message_delta', {'type': 'message_delta',
                            'delta': {'stop_reason': 'end_turn', 'stop_sequence': None},
                            'usage': {'output_tokens': output_units}}),
                        ('message_stop', {'type': 'message_stop'}),
                    ]
                    body = ''.join(f'event: {name}\ndata: {json.dumps(value)}\n\n'
                                   for name, value in events).encode()
                    self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    listener = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    try:
        receiver.url = f'http://127.0.0.1:{listener.server_port}'
        yield receiver
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(5)
