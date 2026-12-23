"""Local-only HTTP transfer service. No external dependencies."""
from __future__ import annotations

from collections import deque
from datetime import datetime
from email.utils import formatdate
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit

PORT_DEFAULT = 8765
MAX_UPLOAD_BYTES = 20 * 1024 ** 3
BUFFER_SIZE = 1024 * 1024
MAX_TEXT_BYTES = 64 * 1024
MAX_DEVICES = 64
DEVICE_ONLINE_SECONDS = 30
SESSION_COOKIE = "lan_device"
_ALLOWED_NETWORKS = tuple(ipaddress.ip_network(x) for x in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12",
    "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10"
))


def client_is_local(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
        return a.version == 4 and any(a in subnet for subnet in _ALLOWED_NETWORKS)
    except ValueError:
        return False


def safe_filename(name: str) -> str:
    """Return a portable *single-component* file name for untrusted uploads."""
    if not isinstance(name, str):
        name = ''
    name = name.replace('\\', '/').split('/')[-1]
    name = ''.join('_' if ord(c) < 32 or c in '<>:"|?*' else c for c in name)
    name = name.strip(' .')
    if not name or name in ('.', '..'):
        name = '未命名文件'
    stem = name.split('.')[0].upper()
    if stem in {'CON', 'PRN', 'AUX', 'NUL'} or (len(stem) == 4 and stem[:3] in ('COM', 'LPT') and stem[3:].isdigit()):
        name = '_' + name
    if len(name.encode('utf-8')) > 210:
        s, e = os.path.splitext(name)
        e = e[:20]
        while len((s + e).encode('utf-8')) > 210 and s:
            s = s[:-1]
        name = (s or '文件') + e
    return name


def unique_path(folder: Path, name: str) -> Path:
    name = safe_filename(name)
    path = folder / name
    base, ext = os.path.splitext(name)
    n = 1
    while path.exists() or path.is_symlink():
        path = folder / f'{base} ({n}){ext}'
        n += 1
    return path


def list_files(folder: Path, allowed=None) -> list[dict]:
    result = []
    try:
        for entry in folder.iterdir():
            if (allowed is not None and entry.name not in allowed) or entry.name.startswith('.') or not entry.is_file() or entry.is_symlink():
                continue
            try:
                stat = entry.stat()
                result.append({"name": entry.name, "size": stat.st_size,
                               "modified": int(stat.st_mtime)})
            except (OSError, PermissionError):
                continue
    except OSError:
        return []
    result.sort(key=lambda item: item['modified'], reverse=True)
    return result[:1000]


def local_ipv4_addresses() -> list[str]:
    """Return useful local interfaces, putting the default route first."""
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(('192.0.2.1', 80))  # Routing decision only, sends no datagram
            ip = s.getsockname()[0]
            if client_is_local(ip) and not ip.startswith('127.'):
                ips.append(ip)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if client_is_local(ip) and not ip.startswith('127.') and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips or ['127.0.0.1']


def choose_device_id(devices, current=None):
    """Keep a manual selection; otherwise select the first connected session."""
    ids = [device['id'] for device in devices]
    return current if current in ids else (ids[0] if ids else None)


class LocalTransferServer:
    def __init__(self, received: Path, shared: Path, webpage: Path,
                 on_event=None, token: str | None = None):
        self.received = Path(received).resolve()
        self.shared = Path(shared).resolve()
        self.received.mkdir(parents=True, exist_ok=True)
        self.shared.mkdir(parents=True, exist_ok=True)
        self.webpage = Path(webpage)
        self.token = token or secrets.token_urlsafe(22)
        self.on_event = on_event
        self.events = deque(maxlen=50)
        self.devices = {}
        self.sessions = {}
        self.device_number = 0
        self.message_id = 0
        self.lock = threading.RLock()
        self.server = None
        self.thread = None
        self.port = None

    def log(self, message: str):
        event = {"time": datetime.now().strftime('%H:%M:%S'), "message": message}
        with self.lock:
            self.events.appendleft(event)
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:
                pass

    @staticmethod
    def _device_type(user_agent):
        ua = user_agent.lower()
        for needle, label in [('ipad', 'iPad'), ('iphone', 'iPhone'), ('android', 'Android'),
                              ('windows', 'Windows'), ('macintosh', 'Mac'), ('linux', 'Linux')]:
            if needle in ua:
                return label
        return '浏览器'

    def connect_device(self, session, ip, user_agent, link_token):
        with self.lock:
            if link_token != self.token:
                raise ValueError('链接已失效')
            device_id = self.sessions.get(session)
            if device_id in self.devices:
                device = self.devices[device_id]
            else:
                if len(self.devices) >= MAX_DEVICES:
                    raise ValueError('设备数量已达上限，请在电脑端重新生成访问密钥')
                self.device_number += 1
                device_id = secrets.token_hex(12)
                session = secrets.token_urlsafe(32)
                device = {'id': device_id, 'number': self.device_number,
                          'type': self._device_type(user_agent), 'ip': ip,
                          'last_seen': time.monotonic(), 'messages': deque(maxlen=100),
                          'events': deque(maxlen=50), 'shared': set(), 'received': set()}
                self.devices[device_id] = device
                self.sessions[session] = device_id
                self.log(f"设备 {device['number']} · {device['type']} 已连接（{ip}）")
            device['last_seen'] = time.monotonic()
            device['ip'] = ip
            return session, self._device_info(device)

    def _device_info(self, device):
        return {'id': device['id'], 'number': device['number'], 'type': device['type'],
                'ip': device['ip'], 'online': time.monotonic() - device['last_seen'] < DEVICE_ONLINE_SECONDS}

    def list_devices(self):
        with self.lock:
            return [self._device_info(device) for device in self.devices.values()]

    def authenticate_device(self, session, ip, link_token):
        with self.lock:
            if link_token != self.token:
                return None
            device_id = self.sessions.get(session)
            device = self.devices.get(device_id)
            if device is None:
                return None
            device['last_seen'] = time.monotonic()
            device['ip'] = ip
            return device_id

    def _require_device(self, device_id):
        device = self.devices.get(device_id)
        if device is None:
            raise ValueError('请先连接并选择目标设备')
        return device

    def _device_event(self, device_id, message):
        with self.lock:
            device = self.devices.get(device_id)
            if device is None:
                return
            device['events'].appendleft({'time': datetime.now().strftime('%H:%M:%S'), 'message': message})
            label = f"设备 {device['number']} · {device['type']}"
            self.log(f'{label}：{message}')

    def add_text(self, direction: str, text: str, device_id: str):
        if direction not in ('phone', 'pc') or not isinstance(text, str) or not text.strip():
            raise ValueError('请输入文字')
        if len(text.encode('utf-8')) > MAX_TEXT_BYTES:
            raise ValueError('单条文字最多 64 KiB')
        with self.lock:
            device = self._require_device(device_id)
            self.message_id += 1
            message = {'id': self.message_id, 'direction': direction,
                       'text': text, 'time': datetime.now().strftime('%H:%M:%S')}
            device['messages'].append(message)
            self._device_event(device_id, '收到设备文字' if direction == 'phone' else '已发送电脑文字')
            return message

    def get_texts(self, device_id):
        with self.lock:
            return list(self._require_device(device_id)['messages'])

    def shared_directory(self, device_id):
        with self.lock:
            device = self._require_device(device_id)
            folder = self.shared / f"设备{device['number']}-{device_id}"
            folder.mkdir(exist_ok=True)
            return folder

    def device_listing(self, device_id):
        with self.lock:
            device = self._require_device(device_id)
            folder = self.shared_directory(device_id)
            shared = set(device['shared'])
            received = set(device['received'])
            events = list(device['events'])[:12]
        return {"shared": list_files(folder, shared), "received": list_files(self.received, received),
                "events": events}

    def share_file(self, src: Path, device_id: str) -> Path:
        """Copy a file atomically and grant access only to the selected device."""
        source = Path(src)
        if not source.is_file():
            raise FileNotFoundError(src)
        with self.lock:
            folder = self.shared_directory(device_id)
            if source.resolve().parent == folder and not source.is_symlink():
                self.devices[device_id]['shared'].add(source.name)
                self._device_event(device_id, f'已分享：{source.name}')
                return source
        temp_fd, temp_name = tempfile.mkstemp(prefix='.copy_', suffix='.part', dir=folder)
        os.close(temp_fd)
        tmp = Path(temp_name)
        try:
            shutil.copy2(source, tmp)
            with self.lock:
                device = self._require_device(device_id)
                target = unique_path(folder, source.name)
                with target.open('xb'):
                    pass
                try:
                    os.replace(tmp, target)
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
                device['shared'].add(target.name)
                self._device_event(device_id, f'已分享：{target.name}')
                return target
        finally:
            tmp.unlink(missing_ok=True)

    def new_token(self):
        with self.lock:
            self.token = secrets.token_urlsafe(22)
            self.devices.clear()
            self.sessions.clear()
            self.device_number = 0
        self.log('访问链接已更新，旧链接及设备会话失效')

    def url_for(self, ip: str | None = None):
        return f'http://{ip or local_ipv4_addresses()[0]}:{self.port}/{self.token}/'

    def start(self, first_port=PORT_DEFAULT):
        service = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            server_version = 'LAN Transfer'
            sys_version = ''

            def log_message(self, fmt, *args):
                pass

            def _headers(self, status: int, content_type: str, length: int, extras=None):
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(length))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('X-Frame-Options', 'DENY')
                if extras:
                    for k, v in extras.items():
                        self.send_header(k, v)
                self.end_headers()

            def _bytes(self, status: int, content: bytes, content_type='application/json; charset=utf-8', extras=None):
                self._headers(status, content_type, len(content), extras)
                try:
                    self.wfile.write(content)
                except (OSError, ConnectionError):
                    pass

            def _json(self, status: int, data: dict, extras=None):
                self._bytes(status, json.dumps(data, ensure_ascii=False).encode('utf-8'), extras=extras)

            def _session(self):
                try:
                    cookie = SimpleCookie(self.headers.get('Cookie', ''))
                    return cookie[SESSION_COOKIE].value if SESSION_COOKIE in cookie else None
                except CookieError:
                    return None

            def _device(self, token):
                device_id = service.authenticate_device(self._session(), self.client_address[0], token)
                if device_id is None:
                    self.close_connection = True
                    self._json(401, {'error': '设备未连接，请重新连接'})
                return device_id

            def _check(self):
                if not client_is_local(self.client_address[0]):
                    self._json(403, {'error': '只允许局域网访问'})
                    return None
                parsed = urlsplit(self.path)
                segments = parsed.path.split('/')
                with service.lock:
                    token = service.token
                if len(segments) < 3 or not hmac.compare_digest(segments[1], token):
                    self._json(404, {'error': '链接无效或已过期'})
                    return None
                return '/' + '/'.join(segments[2:]), parse_qs(parsed.query, keep_blank_values=True), token

            def do_GET(self):
                checked = self._check()
                if checked is None:
                    return
                route, args, token = checked
                if route == '/':
                    try:
                        data = service.webpage.read_bytes()
                    except OSError:
                        return self._json(500, {'error': '网页文件丢失'})
                    self._bytes(200, data, 'text/html; charset=utf-8', {
                        'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'"
                    })
                    return
                device_id = self._device(token)
                if device_id is None:
                    return
                if route == '/api/list':
                    try:
                        self._json(200, service.device_listing(device_id))
                    except ValueError:
                        self._json(401, {'error': '设备会话已失效'})
                elif route == '/api/text':
                    try:
                        self._json(200, {'messages': service.get_texts(device_id)})
                    except ValueError:
                        self._json(401, {'error': '设备会话已失效'})
                elif route == '/api/file':
                    name = args.get('name', [''])[0]
                    if not name or name != safe_filename(name) or name.startswith('.'):
                        return self._json(400, {'error': '文件名无效'})
                    with service.lock:
                        device = service.devices.get(device_id)
                        permitted = device is not None and name in device['shared']
                        folder = service.shared_directory(device_id) if permitted else None
                    if not permitted:
                        return self._json(404, {'error': '找不到文件'})
                    file = folder / name
                    if not permitted or file.is_symlink() or not file.is_file():
                        return self._json(404, {'error': '找不到文件'})
                    try:
                        with file.open('rb') as f:
                            size = file.stat().st_size
                            self._headers(200, 'application/octet-stream', size, {
                                'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name, safe='')}",
                                'Accept-Ranges': 'none',
                            })
                            while data := f.read(BUFFER_SIZE):
                                self.wfile.write(data)
                        service._device_event(device_id, '已下载：' + name)
                    except (OSError, ConnectionError):
                        pass
                else:
                    self._json(404, {'error': '不存在的路径'})

            def do_POST(self):
                checked = self._check()
                if checked is None:
                    self.close_connection = True
                    return
                route, args, token = checked
                if route == '/api/connect':
                    self.close_connection = True
                    try:
                        session, info = service.connect_device(self._session(), self.client_address[0],
                                                               self.headers.get('User-Agent', ''), token)
                    except ValueError as e:
                        return self._json(409, {'error': str(e)})
                    # A per-browser capability, scoped to the random link path.
                    return self._json(200, {'device': info}, {
                        'Set-Cookie': f'{SESSION_COOKIE}={session}; Path=/{token}/; HttpOnly; SameSite=Strict'
                    })
                device_id = self._device(token)
                if device_id is None:
                    return
                if route == '/api/text':
                    try:
                        total = int(self.headers.get('Content-Length', '-1'))
                        if total < 0 or total > MAX_TEXT_BYTES:
                            self.close_connection = True
                            return self._json(413 if total >= 0 else 411, {'error': '文字大小无效或超过 64 KiB'})
                        self.connection.settimeout(10)
                        raw = self.rfile.read(total)
                        if len(raw) != total:
                            raise ValueError('文字传输中断')
                        msg = service.add_text('phone', raw.decode('utf-8'), device_id)
                        return self._json(200, {'ok': True, 'id': msg['id']})
                    except (ValueError, OSError) as e:
                        self.close_connection = True
                        return self._json(400, {'error': str(e)})
                if route != '/api/upload':
                    self.close_connection = True
                    return self._json(404, {'error': '不存在的路径'})
                raw_name = args.get('name', [''])[0]
                name = safe_filename(raw_name)
                try:
                    total = int(self.headers.get('Content-Length', '-1'))
                except ValueError:
                    self.close_connection = True
                    return self._json(411, {'error': '无法识别文件大小'})
                if total < 0:
                    self.close_connection = True
                    return self._json(411, {'error': '需要 Content-Length'})
                if total > MAX_UPLOAD_BYTES:
                    self.close_connection = True
                    return self._json(413, {'error': '单文件上限 20 GB'})
                try:
                    if shutil.disk_usage(service.received).free < total + 8 * 1024 * 1024:
                        self.close_connection = True
                        return self._json(507, {'error': '电脑硬盘剩余空间不足'})
                except OSError:
                    pass
                tmp = None
                try:
                    fd, name_temp = tempfile.mkstemp(prefix='.upload_', suffix='.part', dir=service.received)
                    tmp = Path(name_temp)
                    self.connection.settimeout(30)
                    with os.fdopen(fd, 'wb') as output:
                        remain = total
                        while remain:
                            data = self.rfile.read(min(BUFFER_SIZE, remain))
                            if not data:
                                raise ConnectionError('传输中断')
                            output.write(data)
                            remain -= len(data)
                    with service.lock:
                        device = service._require_device(device_id)
                        target = unique_path(service.received, name)
                        # Reserve the target with exclusive creation, then replace with completed temp.
                        with target.open('xb'):
                            pass
                        try:
                            os.replace(tmp, target)
                        except Exception:
                            target.unlink(missing_ok=True)
                            raise
                        device['received'].add(target.name)
                    tmp = None
                    service._device_event(device_id, '已收到：' + target.name)
                    self._json(200, {'ok': True, 'name': target.name, 'size': total})
                except (ConnectionError, TimeoutError, OSError, ValueError) as e:
                    try:
                        self._json(500, {'error': '上传中断或写入失败'})
                    except Exception:
                        pass
                    service._device_event(device_id, '接收失败：' + name)
                finally:
                    if tmp:
                        tmp.unlink(missing_ok=True)

        last_error = None
        for port in range(first_port, first_port + 15):
            try:
                httpd = ThreadingHTTPServer(('0.0.0.0', port), Handler)
                httpd.daemon_threads = True
                httpd.request_queue_size = 25
                self.server = httpd
                self.port = httpd.server_address[1]
                break
            except OSError as e:
                last_error = e
        else:
            raise OSError(f'没有找到可用端口：{last_error}')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name='LAN Transfer HTTP')
        self.thread.start()
        self.log(f'服务已启动，端口 {self.port}')

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
            self.log('服务已停止')

