"""局域网文件驿站 - Windows desktop GUI (Python stdlib + bundled QR renderer)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))
from qrcode import QRCode, constants
from lan_core import LocalTransferServer, local_ipv4_addresses, choose_device_id
from lan_firewall import authorize_firewall
import pystray
from PIL import Image, ImageDraw

BG = '#0d1525'
CARD = '#172238'
BORDER = '#304260'
FG = '#edf2fb'
MUTED = '#afbed5'
ACCENT = '#82aaff'


def downloads_path() -> Path:
    if sys.platform == 'win32':
        try:
            import winreg
            key_path = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
            guid = '{374DE290-123F-4565-9164-39C4925E467B}'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                raw = winreg.QueryValueEx(key, guid)[0]
            return Path(os.path.expandvars(raw)).expanduser()
        except (OSError, ValueError):
            pass
    return Path.home() / 'Downloads'


def reveal_directory(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == 'win32':
        os.startfile(str(path))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(path)])
    else:
        subprocess.Popen(['xdg-open', str(path)])


class LanTransferApp(tk.Tk):
    def __init__(self, hidden=False, instance=None):
        super().__init__()
        self.instance = instance
        self.tray = None
        self._last_text_id = None
        self._selected_device = None
        self._device_rows = []
        self._device_drafts = {}
        self._quitting = False
        self.title('局域网文件驿站 · LAN Transfer · by pushoutWXS')
        self.geometry('920x960')
        self.minsize(780, 880)
        self.configure(bg=BG)
        self._queue = queue.Queue()
        self._copy_busy = False
        self._firewall_busy = False

        directory = downloads_path() / '局域网文件驿站'
        self.received = directory / '收到的文件'
        self.shared = directory / '分享给手机'
        self.received.mkdir(parents=True, exist_ok=True)
        self.shared.mkdir(parents=True, exist_ok=True)
        self.server = LocalTransferServer(self.received, self.shared, ROOT / 'web' / 'index.html',
                                          on_event=lambda event: self._queue.put(event))
        try:
            self.server.start()
        except Exception as e:
            messagebox.showerror('无法启动文件服务', f'监听端口失败：{e}')
            self.destroy()
            return

        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('Lan.TCombobox', fieldbackground='#21304c', background='#21304c',
                        foreground=FG, arrowcolor=FG, padding=8)
        style.map('Lan.TCombobox', fieldbackground=[('readonly', '#21304c')],
                  foreground=[('readonly', FG)])

        self.build()
        self.ip_values = local_ipv4_addresses()
        self.ip_box['values'] = self.ip_values
        self.ip_var.set(self.ip_values[0])
        self.update_address()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.after(200, self.drain_events)
        self.setup_tray()
        if hidden:
            self.withdraw()
        self.log('手机无需安装 App。与电脑连接同一 Wi-Fi 后，扫描二维码或输入链接即可。')

    def text(self, parent, value, size=12, color=FG, weight='normal', **kwargs):
        return tk.Label(parent, text=value, bg=parent['bg'], fg=color,
                        font=('Microsoft YaHei UI', size, weight), **kwargs)

    def button(self, parent, value, callback, primary=False):
        bg = ACCENT if primary else '#293d5c'
        fg = '#0b1830' if primary else FG
        button = tk.Button(parent, text=value, command=callback,
                           bg=bg, fg=fg, activebackground='#a4c1ff' if primary else '#3a5277',
                           activeforeground=fg, borderwidth=0, relief='flat',
                           padx=17, pady=10, cursor='hand2', font=('Microsoft YaHei UI', 10, 'bold'))
        return button

    def build(self):
        header = tk.Frame(self, bg=BG)
        header.pack(fill='x', padx=28, pady=(24, 15))
        self.text(header, '局域网文件驿站', 23, FG, 'bold').pack(side='left')
        tk.Label(header, text='● 运行中', bg='#14362e', fg='#9becb9',
                 font=('Microsoft YaHei UI', 10), padx=13, pady=7).pack(side='right')
        self.firewall_btn = self.button(header, '一键防火墙授权', self.grant_firewall)
        self.firewall_btn.pack(side='right', padx=(0, 10))
        if sys.platform != 'win32':
            self.firewall_btn.config(state='disabled')
        self.text(self, '电脑作为传输站，手机直接通过浏览器互传文件和文字 · by pushoutWXS', 11, MUTED).pack(
            anchor='w', padx=30, pady=(0, 18))

        main = tk.Frame(self, bg=BG)
        main.pack(fill='both', expand=False, padx=27)
        left = tk.Frame(main, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        left.pack(side='left', fill='both', expand=True, padx=(0, 13))
        right = tk.Frame(main, bg=CARD, highlightbackground=BORDER, highlightthickness=1, width=260)
        right.pack(side='right', fill='y')
        right.pack_propagate(False)

        self.text(left, '手机连接地址', 15, FG, 'bold').pack(anchor='w', padx=19, pady=(20, 4))
        self.text(left, '选择正确的局域网 IP 后，复制地址或扫码连接。', 10, MUTED).pack(anchor='w', padx=19)
        ip_line = tk.Frame(left, bg=CARD)
        ip_line.pack(fill='x', padx=19, pady=(17, 9))
        self.text(ip_line, '电脑 IP', 10, MUTED).pack(side='left')
        self.ip_var = tk.StringVar()
        self.ip_box = ttk.Combobox(ip_line, textvariable=self.ip_var,
                                   state='readonly', style='Lan.TCombobox', width=22)
        self.ip_box.pack(side='left', padx=12, fill='x', expand=True)
        self.ip_box.bind('<<ComboboxSelected>>', lambda e: self.update_address())
        self.button(ip_line, '刷新', self.refresh_ips).pack(side='right')
        self.url_var = tk.StringVar()
        url_field = tk.Entry(left, textvariable=self.url_var, bg='#0d1628', fg='#b2d3ff',
                             readonlybackground='#0d1628', borderwidth=0,
                             font=('Consolas', 11), relief='flat', state='readonly')
        url_field.pack(fill='x', padx=19, ipady=12)
        toolbar = tk.Frame(left, bg=CARD)
        toolbar.pack(anchor='w', padx=19, pady=(12, 15))
        self.button(toolbar, '复制地址', self.copy_url, True).pack(side='left', padx=(0, 8))
        self.button(toolbar, '电脑浏览器打开', self.open_browser).pack(side='left')
        self.text(left, '此链接含临时访问密钥。点击下方按钮可使旧链接失效。', 9, MUTED,
                  wraplength=360, justify='left').pack(anchor='w', padx=19, pady=(0, 7))
        self.button(left, '重新生成访问密钥', self.regenerate).pack(anchor='w', padx=19, pady=(0, 19))

        self.text(right, '扫一扫连接', 14, FG, 'bold').pack(pady=(20, 8))
        self.qr_canvas = tk.Canvas(right, width=216, height=216, bg='white', borderwidth=0,
                                   highlightthickness=0)
        self.qr_canvas.pack(padx=20, pady=(9, 8))
        self.text(right, '仅同一局域网内可连接', 10, MUTED).pack(pady=(4, 10))

        device_bar = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        device_bar.pack(fill='x', padx=27, pady=(12, 0))
        self.text(device_bar, '目标设备', 11, FG, 'bold').pack(side='left', padx=(12, 8), pady=8)
        self.device_box = ttk.Combobox(device_bar, state='disabled', style='Lan.TCombobox', width=34)
        self.device_box.pack(side='left', fill='x', expand=True, padx=(0, 10), pady=6)
        self.device_box.set('等待设备扫码连接')
        self.device_box.bind('<<ComboboxSelected>>', self.select_device)
        self.device_status = self.text(device_bar, '0 台在线', 10, MUTED)
        self.device_status.pack(side='right', padx=(0, 12))

        actions = tk.Frame(self, bg=BG)
        actions.pack(fill='x', padx=27, pady=(17, 13))
        receive_box = tk.Frame(actions, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        receive_box.pack(side='left', fill='both', expand=True, padx=(0, 7))
        self.text(receive_box, '手机 → 电脑', 14, FG, 'bold').pack(anchor='w', padx=17, pady=(14, 3))
        self.text(receive_box, '手机上传的文件将自动保存在收件箱', 10, MUTED).pack(anchor='w', padx=17)
        self.button(receive_box, '打开收到的文件', lambda: reveal_directory(self.received)).pack(
            anchor='w', padx=17, pady=(13, 16))
        share_box = tk.Frame(actions, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        share_box.pack(side='right', fill='both', expand=True, padx=(7, 0))
        self.text(share_box, '电脑 → 目标设备', 14, FG, 'bold').pack(anchor='w', padx=17, pady=(14, 3))
        self.text(share_box, '仅当前选中的设备可下载分享文件', 10, MUTED).pack(anchor='w', padx=17)
        bar = tk.Frame(share_box, bg=CARD)
        bar.pack(anchor='w', padx=17, pady=(13, 16))
        self.share_btn = self.button(bar, '添加分享文件', self.add_shared, True)
        self.share_btn.pack(side='left', padx=(0, 8))
        self.open_shared_btn = self.button(bar, '打开目标目录', self.open_device_directory)
        self.open_shared_btn.pack(side='left')

        chat = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        chat.pack(fill='x', padx=27, pady=(0, 13))
        self.text(chat, '当前设备 · 双向文字传输', 14, FG, 'bold').pack(anchor='w', padx=17, pady=(9, 4))
        self.text_history = tk.Text(chat, bg='#121c2f', fg=FG, height=4, wrap='word',
                                    font=('Microsoft YaHei UI', 10), borderwidth=0)
        self.text_history.pack(fill='x', padx=17)
        self.text_history.configure(state='disabled')
        compose = tk.Frame(chat, bg=CARD)
        compose.pack(fill='x', padx=17, pady=(8, 10))
        self.text_input = tk.Text(compose, bg='#21304c', fg=FG, insertbackground=FG,
                                  height=3, wrap='word', font=('Microsoft YaHei UI', 10), borderwidth=0)
        self.text_input.pack(side='left', fill='both', expand=True)
        controls = tk.Frame(compose, bg=CARD)
        controls.pack(side='right', padx=(8, 0))
        self.send_btn = self.button(controls, '发送文字', self.send_text, True)
        self.send_btn.pack(fill='x')
        self.copy_text_btn = self.button(controls, '复制最新收到', self.copy_latest_text)
        self.copy_text_btn.pack(fill='x', pady=(4, 0))
        self.text_input.bind('<Control-Return>', lambda e: (self.send_text(), 'break')[1])

        log_title = tk.Frame(self, bg=BG)
        log_title.pack(fill='x', padx=29, pady=(0, 6))
        self.text(log_title, '最近活动', 12, FG, 'bold').pack(side='left')
        self.text(log_title, f'端口 {self.server.port} · 文件不会上传到互联网', 9, MUTED).pack(side='right')
        self.log_text = tk.Text(self, bg='#121c2f', fg=MUTED, borderwidth=0,
                                font=('Consolas', 10), wrap='word', height=5,
                                highlightbackground=BORDER, highlightthickness=1, padx=13, pady=10)
        self.log_text.pack(fill='both', expand=True, padx=27, pady=(0, 18))
        self.log_text.configure(state='disabled')
        self.refresh_devices()

    def _change_device(self, device_id):
        if device_id == self._selected_device:
            return
        previous = self._selected_device
        if previous:
            self._device_drafts[previous] = self.text_input.get('1.0', 'end-1c')
        self._selected_device = device_id
        self.text_input.delete('1.0', 'end')
        if device_id:
            self.text_input.insert('1.0', self._device_drafts.get(device_id, ''))
        self._last_text_id = None
        self.refresh_texts()

    def select_device(self, _event=None):
        index = self.device_box.current()
        if 0 <= index < len(self._device_rows):
            self._change_device(self._device_rows[index]['id'])

    def refresh_devices(self):
        rows = self.server.list_devices()
        selected = choose_device_id(rows, self._selected_device)
        ids = [d['id'] for d in rows]
        self._device_drafts = {k: v for k, v in self._device_drafts.items() if k in ids}
        if rows != self._device_rows:
            self._device_rows = rows
            labels = [f"设备 {d['number']} · {d['type']} · {d['ip']} · {'在线' if d['online'] else '离线'}" for d in rows]
            self.device_box.config(values=labels, state='readonly' if rows else 'disabled')
            self.device_status.config(text=f"{sum(d['online'] for d in rows)}/{len(rows)} 台在线")
        if selected is not None:
            index = ids.index(selected)
            if self.device_box.current() != index:
                self.device_box.current(index)
        else:
            self.device_box.set('等待设备扫码连接')
        self._change_device(selected)
        state = 'normal' if selected else 'disabled'
        self.send_btn.config(state=state)
        self.copy_text_btn.config(state=state)
        self.open_shared_btn.config(state=state)
        if not self._copy_busy:
            self.share_btn.config(state=state)

    def _selected_device_label(self):
        return next((f"设备 {d['number']} · {d['type']}" for d in self._device_rows
                     if d['id'] == self._selected_device), '未选择设备')

    def send_text(self):
        value = self.text_input.get('1.0', 'end-1c')
        try:
            self.server.add_text('pc', value, self._selected_device)
        except ValueError as e:
            messagebox.showwarning('文字发送', str(e))
            return
        self.text_input.delete('1.0', 'end')
        self.refresh_texts()

    def refresh_texts(self):
        try:
            messages = self.server.get_texts(self._selected_device) if self._selected_device else []
        except ValueError:
            messages = []
        latest = (self._selected_device, messages[-1]['id'] if messages else 0)
        if latest == self._last_text_id:
            return
        self._last_text_id = latest
        self.text_history.config(state='normal')
        self.text_history.delete('1.0', 'end')
        for msg in messages:
            label = '设备' if msg['direction'] == 'phone' else '电脑'
            self.text_history.insert('end', f"[{msg['time']}] {label}：{msg['text']}\n")
        self.text_history.see('end')
        self.text_history.config(state='disabled')

    def copy_latest_text(self):
        try:
            messages = self.server.get_texts(self._selected_device)
        except ValueError:
            return
        for msg in reversed(messages):
            if msg['direction'] == 'phone':
                self.clipboard_clear()
                self.clipboard_append(msg['text'])
                self.log('已复制最新收到的文字')
                return
        self.log('尚未收到手机文字')

    def setup_tray(self):
        image = Image.new('RGBA', (64, 64), '#304b86')
        draw = ImageDraw.Draw(image)
        draw.line((12, 23, 52, 23), fill='white', width=6)
        draw.polygon([(52, 23), (40, 13), (40, 33)], fill='white')
        draw.line((12, 42, 52, 42), fill='white', width=6)
        draw.polygon([(12, 42), (24, 32), (24, 52)], fill='white')
        self.tray = pystray.Icon('LANTransfer', image, '局域网文件驿站',
            pystray.Menu(
                pystray.MenuItem('打开文件驿站', lambda *_: self._queue.put({'tray': 'show'}), default=True),
                pystray.MenuItem('退出', lambda *_: self._queue.put({'tray': 'exit'}))))
        self.tray.run_detached()

    def show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()
        self.refresh_ips()

    def refresh_ips(self):
        current = self.ip_var.get()
        self.ip_values = local_ipv4_addresses()
        self.ip_box['values'] = self.ip_values
        self.ip_var.set(current if current in self.ip_values else self.ip_values[0])
        self.update_address()

    def update_address(self):
        self.url_var.set(self.server.url_for(self.ip_var.get()))
        self.draw_qr(self.url_var.get())

    def draw_qr(self, data):
        qr = QRCode(error_correction=constants.ERROR_CORRECT_M, box_size=1, border=4)
        qr.add_data(data)
        qr.make(fit=True)
        matrix = qr.get_matrix()
        self.qr_canvas.delete('all')
        count = len(matrix)
        scale = 216 / count
        for y, row in enumerate(matrix):
            for x, filled in enumerate(row):
                if filled:
                    self.qr_canvas.create_rectangle(x * scale, y * scale,
                        (x + 1) * scale + .12, (y + 1) * scale + .12,
                        outline='', fill='#101728')

    def copy_url(self):
        self.clipboard_clear()
        self.clipboard_append(self.url_var.get())
        self.log('已复制连接地址')

    def open_browser(self):
        webbrowser.open(self.url_var.get())

    def regenerate(self):
        if not messagebox.askyesno('确认更换访问链接', '旧链接会立即失效，手机需要重新扫描二维码。\n确定继续吗？'):
            return
        self.server.new_token()
        self._device_drafts.clear()
        self.refresh_devices()
        self.update_address()

    def grant_firewall(self):
        if self._firewall_busy:
            return
        self._firewall_busy = True
        self.firewall_btn.config(state='disabled', text='正在授权…')
        port = self.server.port

        def worker():
            try:
                authorize_firewall(port)
            except Exception as exc:
                self._queue.put({'firewall': 'error', 'message': str(exc)})
            else:
                self._queue.put({'firewall': 'ok', 'port': port})

        threading.Thread(target=worker, daemon=True).start()

    def open_device_directory(self):
        try:
            reveal_directory(self.server.shared_directory(self._selected_device))
        except (ValueError, OSError) as exc:
            messagebox.showwarning('打开目录', str(exc))

    def add_shared(self):
        if self._copy_busy or not self._selected_device:
            return
        device_id = self._selected_device
        label = self._selected_device_label()
        names = filedialog.askopenfilenames(title=f'选择发送给 {label} 的文件')
        if not names:
            return
        self._copy_busy = True
        self.share_btn.config(state='disabled', text='正在添加…')
        def worker():
            errors = []
            for name in names:
                try:
                    self.server.share_file(Path(name), device_id)
                except Exception as e:
                    errors.append(f'{Path(name).name}: {e}')
            self._queue.put({'done': True, 'errors': errors})
        threading.Thread(target=worker, daemon=True).start()

    def log(self, message):
        self.log_text.config(state='normal')
        self.log_text.insert('1.0', message + '\n')
        self.log_text.config(state='disabled')

    def drain_events(self):
        try:
            while True:
                event = self._queue.get_nowait()
                if event.get('tray') == 'exit':
                    self.quit_app()
                    return
                elif event.get('tray') == 'show':
                    self.show_window()
                elif event.get('firewall'):
                    self._firewall_busy = False
                    self.firewall_btn.config(state='normal', text='一键防火墙授权')
                    if event['firewall'] == 'ok':
                        msg = f"已添加 TCP {event['port']} 专用及公用网络防火墙规则（仅本地子网）。"
                        self.log(msg)
                        messagebox.showinfo('防火墙授权成功', msg + '\n请重新扫码连接。若仍无法连接，请检查 VPN、设备隔离或其他防火墙策略。')
                    else:
                        self.log('防火墙授权未完成：' + event['message'])
                        messagebox.showwarning('防火墙授权未完成', event['message'])
                elif event.get('done'):
                    self._copy_busy = False
                    self.share_btn.config(state='normal', text='添加分享文件')
                    if event['errors']:
                        messagebox.showwarning('部分文件添加失败', '\n'.join(event['errors'][:10]))
                else:
                    self.log(f"[{event['time']}] {event['message']}")
        except queue.Empty:
            pass
        self.refresh_devices()
        self.refresh_texts()
        if self.instance and self.instance.signaled():
            self.show_window()
        self.after(220, self.drain_events)

    def close(self):
        if self.tray and self.tray.visible:
            self.withdraw()
        else:
            self.iconify()

    def quit_app(self):
        if self._quitting:
            return
        self._quitting = True
        try:
            if self.tray:
                self.tray.stop()
            self.server.stop()
        finally:
            self.destroy()


class SingleInstance:
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.k = ctypes.WinDLL('kernel32', use_last_error=True)
        self.k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self.k.CreateMutexW.restype = wintypes.HANDLE
        self.k.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        self.k.CreateEventW.restype = wintypes.HANDLE
        self.k.SetEvent.argtypes = [wintypes.HANDLE]
        self.k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.mutex = self.k.CreateMutexW(None, False, r'Local\LANTransfer.Singleton.v1')
        self.existing = ctypes.get_last_error() == 183
        self.event = self.k.CreateEventW(None, False, False, r'Local\LANTransfer.Show.v1')
    def signaled(self):
        return self.k.WaitForSingleObject(self.event, 0) == 0
    def signal(self):
        self.k.SetEvent(self.event)
    def close(self):
        self.k.CloseHandle(self.event)
        self.k.CloseHandle(self.mutex)


def release_self_test(report_path):
    # Isolated, noninteractive verification of frozen runtime, QR and HTTP service.
    import tempfile
    import urllib.request
    import http.cookiejar
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        service = LocalTransferServer(root / 'received', root / 'shared', ROOT / 'web' / 'index.html')
        service.start(first_port=0)
        try:
            url = service.url_for('127.0.0.1')
            qr = QRCode()
            qr.add_data(url)
            qr.make(fit=True)
            image = qr.make_image()
            image.save(root / 'test-qr.png')
            browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with browser.open(url, timeout=5) as response:
                page = response.read().decode('utf-8')
                assert response.status == 200 and 'pushoutWXS' in page
            with browser.open(url + 'api/connect', data=b'', timeout=5) as response:
                device = json.load(response)['device']
            with browser.open(url + 'api/upload?name=release-test.txt', data=b'release smoke test', timeout=5) as response:
                assert response.status == 200
            assert (root / 'received' / 'release-test.txt').read_bytes() == b'release smoke test'
            service.add_text('pc', 'device-specific', device['id'])
            other = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with other.open(url + 'api/connect', data=b'', timeout=5) as response:
                assert json.load(response)['device']['id'] != device['id']
            with other.open(url + 'api/text', timeout=5) as response:
                assert json.load(response)['messages'] == []
            Path(report_path).write_text(json.dumps({'ok': True, 'frozen': bool(getattr(sys, 'frozen', False)), 'qr': True, 'http_upload': True, 'multi_device': True}), encoding='utf-8')
        finally:
            service.stop()


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--self-test':
        release_self_test(sys.argv[2])
        sys.exit(0)
    instance = SingleInstance() if sys.platform == 'win32' else None
    try:
        if instance and instance.existing:
            if '--tray' not in sys.argv:
                instance.signal()
        else:
            app = LanTransferApp(hidden='--tray' in sys.argv, instance=instance)
            app.mainloop()
    finally:
        if instance:
            instance.close()

