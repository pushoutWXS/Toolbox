from pathlib import Path
import sys
import socket
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lan_core import LocalTransferServer, safe_filename, client_is_local


class TestTransfer(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.service = LocalTransferServer(root / 'received', root / 'shared',
                                           ROOT / 'web' / 'index.html')
        self.service.start(first_port=0)
        self.url = self.service.url_for('127.0.0.1')

    def tearDown(self):
        self.service.stop()
        self.dir.cleanup()

    def req(self, route='', data=None):
        return urllib.request.urlopen(self.url + route, data=data, timeout=3)

    def test_webpage(self):
        with self.req() as res:
            self.assertEqual(res.status, 200)
            self.assertIn('局域网文件驿站', res.read().decode('utf8'))
            self.assertEqual(res.headers.get('Referrer-Policy'), 'no-referrer')

    def test_roundtrip_and_duplicates(self):
        content = b'hello world' * 4000
        for i in range(2):
            with self.req('api/upload?name=' + urllib.parse.quote('你好.zip'), data=content) as res:
                data = __import__('json').loads(res.read().decode())
                self.assertTrue(data['ok'])
                self.assertEqual(data['name'], '你好.zip' if i == 0 else '你好 (1).zip')
        self.assertEqual((self.service.received / '你好.zip').read_bytes(), content)
        self.assertEqual((self.service.received / '你好 (1).zip').read_bytes(), content)
        f = self.service.received / '你好.zip'
        shared = self.service.share_file(f)
        self.assertEqual(shared.name, '你好.zip')
        with self.req('api/file?name=' + urllib.parse.quote(shared.name)) as response:
            self.assertEqual(response.read(), content)
        with self.req('api/list') as response:
            listing = __import__('json').loads(response.read())
            self.assertEqual(len(listing['received']), 2)
            self.assertEqual(len(listing['shared']), 1)

    def test_sanitize_untrusted_name(self):
        content = b'abcd'
        with self.req('api/upload?name=' + urllib.parse.quote('../..\\secret.txt'), data=content) as response:
            self.assertEqual(__import__('json').loads(response.read())['name'], 'secret.txt')
        self.assertEqual((self.service.received / 'secret.txt').read_bytes(), content)
        self.assertEqual(safe_filename('CON'), '_CON')
        self.assertEqual(safe_filename('a/b/c'), 'c')
        for name in ('../lan_core.py', 'secret.txt', '../secret.txt'):
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.req('api/file?name=' + urllib.parse.quote(name)).close()
            self.assertIn(error.exception.code, [400, 404])

    def test_access_secret(self):
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f'http://127.0.0.1:{self.service.port}/api/list')
        self.assertEqual(error.exception.code, 404)
        old = self.url
        self.service.new_token()
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(old + 'api/list')
        self.assertEqual(error.exception.code, 404)
        self.url = self.service.url_for('127.0.0.1')
        self.assertEqual(self.req('api/list').status, 200)

    def test_text_roundtrip(self):
        import json
        text = '手机文字 <script>\n第二行'
        with self.req('api/text', text.encode('utf-8')) as res:
            self.assertTrue(json.load(res)['ok'])
        self.service.add_text('pc', '电脑文字\n第二行')
        with self.req('api/text') as res:
            messages = json.load(res)['messages']
        self.assertEqual([m['direction'] for m in messages], ['phone', 'pc'])
        self.assertEqual(messages[0]['text'], text)
        self.assertEqual(messages[1]['text'], '电脑文字\n第二行')
        for data, code in [(b' ', 400), (b'x'*65537, 413), (b'\xff', 400)]:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.req('api/text', data).close()
            self.assertEqual(error.exception.code, code)
            error.exception.close()
        old = self.url
        self.service.new_token()
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(old + 'api/text', timeout=3)
        self.assertEqual(error.exception.code, 404)
        error.exception.close()

    def test_nonlocal_filter(self):
        self.assertFalse(client_is_local('8.8.8.8'))
        self.assertTrue(client_is_local('192.168.1.14'))
        self.assertTrue(client_is_local('127.0.0.1'))

    def test_size_limit(self):
        with socket.create_connection(('127.0.0.1', self.service.port), timeout=2) as conn:
            request = (f'POST /{self.service.token}/api/upload?name=huge.bin HTTP/1.1\r\n'
                       f'Host: localhost\r\nContent-Length: {21 * 1024**3}\r\n'
                       f'Connection: close\r\n\r\n')
            conn.sendall(request.encode('ascii'))
            response = conn.recv(4096)
            self.assertIn(b'413', response.split(b'\r\n')[0])
        self.assertFalse((self.service.received / 'huge.bin').exists())



if __name__ == '__main__':
    unittest.main()
