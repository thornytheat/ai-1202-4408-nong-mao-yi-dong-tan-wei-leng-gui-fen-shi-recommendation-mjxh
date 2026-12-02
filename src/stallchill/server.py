from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from urllib.parse import parse_qs, urlsplit

from .storage import Problem, encoded


ROOT_ROUTE = '/api/chill'
MAX_BODY = 1_000_000
LOG = logging.getLogger(__name__)


class Service(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, desk, operator=None, readers=None):
        self.desk = desk
        self.operator = operator
        self.readers = readers or {}
        super().__init__(address, JSONHandler)

    def principal(self, authorization, operator=False):
        if authorization is None and not operator:
            return 'reader'
        prefix, _, token = (authorization or '').partition(' ')
        if prefix.casefold() != 'bearer' or not token or not token.isascii():
            raise Problem('unauthenticated', 'supply a valid bearer key', 401)
        if operator:
            if self.operator and compare_digest(self.operator, token):
                return 'operator'
            raise Problem('operator_required', 'operator key required', 403)
        for principal, key in self.readers.items():
            if compare_digest(key, token):
                return principal
        raise Problem('unauthenticated', 'reader key is unknown', 401)

    def routes(self):
        base = ['GET /healthz', 'GET /routes', f'POST {ROOT_ROUTE}', f'GET {ROOT_ROUTE}/receipt?request_id=…',
                f'POST {ROOT_ROUTE}/feedback', f'POST {ROOT_ROUTE}/order', f'GET {ROOT_ROUTE}/order?order_id=…',
                f'POST {ROOT_ROUTE}/return', 'GET /api/admin/editions']
        return base + [f'POST /api/admin/{name}' for name in self.desk.commands]


class JSONHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def log_message(self, format, *args):
        if len(args) >= 2:
            LOG.info('HTTP %s %s', self.command, args[1])

    def send_json(self, status, response):
        raw = encoded(response).encode(encoding='utf-8')
        self.send_response(status)
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',f'{len(raw)}')
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(raw)

    def payload(self):
        import re

        mime = self.headers.get('Content-Type','').split(';',1)[0].lower().strip()
        if mime != 'application/json':
            raise Problem('invalid_content_type','submit an application/json document',415)
        size = self.headers.get('Content-Length','')
        if re.fullmatch(r'[0-9]{1,12}',size) is None:
            raise Problem('length_required','content length missing or malformed',411)
        limit = int(size)
        if not 1 <= limit <= MAX_BODY:
            raise Problem('oversize_body','request body exceeds accepted size',413)
        parser = json.JSONDecoder(parse_constant=reject_number)
        try:
            data = self.rfile.read(limit)
            if len(data) < limit:
                raise ValueError('partial content')
            return parser.decode(data.decode('utf-8'))
        except (ValueError,UnicodeError,RecursionError):
            raise Problem('invalid_json','could not decode document',400) from None

    def dispatch(self):
        parts = urlsplit(self.path)
        authorization = self.headers.get('Authorization')
        dashboard = self.server
        workspace = dashboard.desk
        path = tuple(parts.path[1:].split('/'))
        if path[:2] == ('api','admin') and len(path) == 3:
            dashboard.principal(authorization,operator=True)
            return self.manage_endpoint(path[-1],workspace)
        if self.command == 'GET':
            if path == ('routes',):
                return {'routes':dashboard.routes()}
            if path == ('healthz',):
                return dict(engine='sqlite-wal',status='ok',service='stallchill')
            if path == ('api','chill','receipt'):
                origin = dashboard.principal(authorization)
                parameters = parse_qs(parts.query,keep_blank_values=True,max_num_fields=8)
                references = parameters.get('request_id', [])
                if len(references) != 1:
                    raise Problem('invalid_request_id','missing or repeated receipt identifier',400)
                return workspace.receipt(origin,references[0])
            if path == ('api','chill','order'):
                origin = dashboard.principal(authorization)
                parameters = parse_qs(parts.query,keep_blank_values=True,max_num_fields=8)
                references = parameters.get('order_id', [])
                if len(references) != 1:
                    raise Problem('invalid_order_id','missing or repeated order identifier',400)
                return workspace.order(origin,references[0])
        elif path in (('api','chill'),('api','chill','feedback'),('api','chill','order'),
                      ('api','chill','issue'),('api','chill','return')):
            origin = dashboard.principal(authorization)
            issued = self.payload()
            if path[-1]=='feedback':
                return workspace.feedback(origin,issued)
            if path[-1]=='return':
                return workspace.return_feedback(origin,issued)
            return workspace.search(issued,origin)
        raise Problem('route_missing','route not registered',404)


    def manage_endpoint(self, action, desk):
        if action == 'editions' and self.command=='GET':
            return desk.editions()
        if self.command=='POST' and action in desk.commands:
            return desk.manage(action,self.payload())
        raise Problem('route_missing','operator action not registered',404)

    def respond(self):
        try:
            try:
                response = self.dispatch()
            except Problem as rejection:
                self.send_json(rejection.status,dict(detail=str(rejection),error=rejection.code))
            except (ValueError,TimeoutError):
                self.send_json(400,dict(error='bad_request'))
            else:
                self.send_json(200,response)
        except ConnectionError:
            return

    do_GET = respond
    do_POST = respond


def reject_number(value):
    raise ValueError(f'{value} is not a JSON number')


def credentials():
    operator = os.getenv('SEARCH_OPERATOR_KEY') or None
    tokens = json.loads(os.getenv('SEARCH_READER_KEYS') or '{}')
    if not isinstance(tokens, dict) or any(not isinstance(key, str) or not key.isascii() or not key
                                           for key in tokens.values()):
        raise ValueError('SEARCH_READER_KEYS must map principal names to ASCII keys')
    if operator and not operator.isascii():
        raise ValueError('SEARCH_OPERATOR_KEY must be ASCII')
    if len(set(tokens.values())) != len(tokens) or (operator is not None and operator in tokens.values()):
        raise ValueError('reader and operator keys must be distinct')
    if 'reader' in tokens:
        raise ValueError('reader is reserved for anonymous public access')
    return operator, tokens
