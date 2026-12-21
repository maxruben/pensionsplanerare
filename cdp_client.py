"""Minimal klient för Chrome DevTools Protocol (CDP) — bara standardbiblioteket.

Ersätter Selenium i minpension-wizarden. Selenium behöver chromedriver.exe
och hittar den via selenium-manager.exe, som Windows Smart App Control
blockerar (osignerad). Wizarden startar redan Chrome med
--remote-debugging-port, så vi kan prata med Chrome direkt:

- HTTP-endpoints på porten (/json/list, /json/new, /json/close, /json/activate)
  för att lista, öppna, stänga och aktivera flikar.
- En WebSocket per flik för CDP-kommandon (Runtime.evaluate,
  Input.dispatchMouseEvent).

WebSocket-klienten implementerar bara det som behövs (RFC 6455, klient-sidan):
handshake, maskerade textramar ut, text-/fortsättnings-/ping-/close-ramar in.
Ingen Origin-header skickas — då kräver Chrome inte --remote-allow-origins.
"""

import base64
import json
import os
import socket
import struct
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_HOST = '127.0.0.1'


class CdpError(Exception):
    """Fel från Chrome eller från anslutningen till Chrome."""


# ---- HTTP-endpoints --------------------------------------------------------

def _http(port: int, path: str, method: str = 'GET', timeout: float = 5.0):
    url = f'http://{DEFAULT_HOST}:{port}{path}'
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', errors='replace')
    except (urllib.error.URLError, OSError) as e:
        raise CdpError(f'Kunde inte nå Chrome på port {port}: {e}') from e
    try:
        return json.loads(body)
    except ValueError:
        return body


def list_pages(port: int) -> list:
    """Alla vanliga flikar (type == 'page'), i den ordning Chrome listar dem."""
    targets = _http(port, '/json/list')
    if not isinstance(targets, list):
        return []
    return [
        t for t in targets
        if t.get('type') == 'page' and t.get('webSocketDebuggerUrl')
        and not (t.get('url') or '').startswith(('devtools://', 'chrome-extension://'))
    ]


def new_page(port: int, url: str) -> dict:
    """Öppna en ny flik med given URL. Returnerar target-info (id, ws-url …)."""
    # Chrome ≥ 111 kräver PUT för /json/new
    target = _http(port, '/json/new?' + urllib.parse.quote(url, safe=':/?&=#%'),
                   method='PUT')
    if not isinstance(target, dict) or 'id' not in target:
        raise CdpError(f'Chrome kunde inte öppna ny flik: {target!r}')
    return target


def close_page(port: int, target_id: str):
    _http(port, f'/json/close/{target_id}')


def activate_page(port: int, target_id: str):
    _http(port, f'/json/activate/{target_id}')


# ---- WebSocket --------------------------------------------------------------

class _WebSocket:
    def __init__(self, ws_url: str, timeout: float = 10.0):
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or DEFAULT_HOST
        port = parsed.port or 80
        path = parsed.path or '/'
        if parsed.query:
            path += '?' + parsed.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode('ascii')
        request = (
            f'GET {path} HTTP/1.1\r\n'
            f'Host: {host}:{port}\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {key}\r\n'
            'Sec-WebSocket-Version: 13\r\n'
            '\r\n'
        )
        self.sock.sendall(request.encode('ascii'))
        header = b''
        while b'\r\n\r\n' not in header:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CdpError('Chrome stängde anslutningen under handskakningen')
            header += chunk
        head, _, self._buf = header.partition(b'\r\n\r\n')
        status_line = head.split(b'\r\n', 1)[0].decode('latin-1')
        if ' 101 ' not in status_line + ' ':
            raise CdpError(f'WebSocket-handskakning misslyckades: {status_line}')

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise CdpError('Anslutningen till Chrome bröts')
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def _send_frame(self, opcode: int, payload: bytes):
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack('>H', n)
        else:
            header += bytes([0x80 | 127]) + struct.pack('>Q', n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_text(self, text: str):
        self._send_frame(0x1, text.encode('utf-8'))

    def recv_text(self) -> str:
        """Läs nästa kompletta textmeddelande (hanterar fragment och ping)."""
        parts = []
        while True:
            b0, b1 = self._recv_exact(2)
            fin = b0 & 0x80
            opcode = b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self._recv_exact(8))[0]
            if b1 & 0x80:  # server ska inte maskera, men hantera ändå
                mask = self._recv_exact(4)
                payload = bytes(
                    b ^ mask[i % 4] for i, b in enumerate(self._recv_exact(n))
                )
            else:
                payload = self._recv_exact(n)
            if opcode == 0x8:  # close
                raise CdpError('Chrome stängde anslutningen till fliken')
            if opcode == 0x9:  # ping → pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            parts.append(payload)
            if fin:
                return b''.join(parts).decode('utf-8', errors='replace')

    def close(self):
        try:
            self._send_frame(0x8, b'')
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---- En ansluten flik --------------------------------------------------------

class CdpPage:
    """CDP-anslutning till en flik. Används som en mycket liten 'driver'."""

    def __init__(self, target: dict, timeout: float = 15.0):
        self.target_id = target['id']
        self._ws = _WebSocket(target['webSocketDebuggerUrl'], timeout=timeout)
        self._next_id = 0

    def send(self, method: str, params: dict = None) -> dict:
        self._next_id += 1
        msg_id = self._next_id
        self._ws.send_text(json.dumps(
            {'id': msg_id, 'method': method, 'params': params or {}},
        ))
        while True:
            msg = json.loads(self._ws.recv_text())
            if msg.get('id') != msg_id:
                continue  # händelser eller svar på äldre anrop
            if 'error' in msg:
                err = msg['error']
                raise CdpError(f"{method}: {err.get('message')} ({err.get('code')})")
            return msg.get('result', {})

    def execute(self, js_body: str):
        """Kör JS som funktionskropp (som Seleniums execute_script, utan
        arguments) och returnerar värdet som Python-objekt."""
        res = self.send('Runtime.evaluate', {
            'expression': f'(function(){{\n{js_body}\n}})()',
            'returnByValue': True,
            'awaitPromise': True,
            'userGesture': True,
        })
        if res.get('exceptionDetails'):
            det = res['exceptionDetails']
            text = (det.get('exception') or {}).get('description') or det.get('text')
            raise CdpError(f'JavaScript-fel: {text}')
        return (res.get('result') or {}).get('value')

    def current_url(self) -> str:
        return self.execute('return location.href;') or ''

    def click_at(self, x: float, y: float):
        """Riktigt (isTrusted) musklick på viewport-koordinater — Angular
        ignorerar ofta syntetiska JS-klick."""
        base = {'x': x, 'y': y, 'button': 'left', 'clickCount': 1}
        self.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
        self.send('Input.dispatchMouseEvent', {'type': 'mousePressed', **base})
        self.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', **base})

    def click_selector(self, selector: str) -> str:
        """Scrolla in första elementet som matchar selector och klicka det med
        ett riktigt musklick. Faller tillbaka på JS-click om elementet saknar
        synlig yta. Returnerar använd metod, eller '' om elementet saknas."""
        sel = json.dumps(selector)
        rect = self.execute(f"""
            const el = document.querySelector({sel});
            if (!el) return null;
            el.scrollIntoView({{block: 'center'}});
            const r = el.getBoundingClientRect();
            return {{x: r.left + r.width / 2, y: r.top + r.height / 2,
                     w: r.width, h: r.height}};
        """)
        if not rect:
            return ''
        if rect['w'] > 0 and rect['h'] > 0:
            self.click_at(rect['x'], rect['y'])
            return 'mouse'
        self.execute(f'document.querySelector({sel}).click(); return true;')
        return 'js.click'

    def close(self):
        self._ws.close()


def connect_best_page(port: int, prefer_substring: str = 'minpension.se') -> CdpPage:
    """Anslut till den flik som troligast är användarens: första flik vars
    URL innehåller prefer_substring, annars första vanliga flik."""
    pages = list_pages(port)
    if not pages:
        raise CdpError('Hittade ingen öppen flik i Chrome')
    preferred = [p for p in pages if prefer_substring in (p.get('url') or '')]
    return CdpPage((preferred or pages)[0])
