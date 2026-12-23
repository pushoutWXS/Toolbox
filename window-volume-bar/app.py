import os, sys, json, logging, ctypes, time
from ctypes import wintypes
from pathlib import Path
ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "lib"))
from PySide6 import QtCore, QtGui, QtWidgets, QtNetwork
from pycaw.pycaw import AudioUtilities
import psutil
from auto_volume import AutoVolume

logging.basicConfig(filename=str(ROOT / "app.log"), level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
u = ctypes.windll.user32
u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
u.GetForegroundWindow.restype = wintypes.HWND
u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u.IsWindowVisible.argtypes = [wintypes.HWND]
u.IsIconic.argtypes = [wintypes.HWND]
u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
u.GetAncestor.restype = wintypes.HWND
u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
u.GetWindow.restype = wintypes.HWND
u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
u.SetWindowPos.restype = wintypes.BOOL
WinEventProc = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, ctypes.c_long, ctypes.c_long, wintypes.DWORD, wintypes.DWORD)
u.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, WinEventProc, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
u.SetWinEventHook.restype = wintypes.HANDLE
u.UnhookWinEvent.argtypes = [wintypes.HANDLE]

class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT)]

u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
u.GetWindowPlacement.restype = wintypes.BOOL

CONFIG = ROOT / "config.json"
DEFAULT = [{"name":"QQ 通话", "exe":"QQ.exe", "title":"通话"}, {"name":"UU 远程", "exe":"GameViewer.exe", "title":""}]

def windows(include_minimized=False):
    result = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(h, _):
        if not u.IsWindowVisible(h) or (u.IsIconic(h) and not include_minimized): return True
        n = u.GetWindowTextLengthW(h)
        if not n: return True
        b = ctypes.create_unicode_buffer(n+1); u.GetWindowTextW(h, b, n+1)
        pid = wintypes.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        try:
            p = psutil.Process(pid.value)
            exe = p.name()
            if pid.value != os.getpid(): result.append((int(h), b.value, exe))
        except (psutil.Error, OSError): pass
        return True
    u.EnumWindows(callback, 0)
    return result


def matching_observations(entries, wins):
    result = {}
    for index, entry in enumerate(entries):
        candidates = []
        for hwnd, title, exe in wins:
            if exe.casefold() != entry["exe"].casefold() or entry["title"].casefold() not in title.casefold():
                continue
            minimized = bool(u.IsIconic(hwnd))
            rect = wintypes.RECT()
            if minimized:
                placement = WINDOWPLACEMENT()
                placement.length = ctypes.sizeof(WINDOWPLACEMENT)
                if not u.GetWindowPlacement(hwnd, ctypes.byref(placement)): continue
                rect = placement.rcNormalPosition
            elif not u.GetWindowRect(hwnd, ctypes.byref(rect)):
                continue
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width >= 200 and height >= 120:
                candidates.append((width * height, hwnd, minimized))
        if candidates:
            _, hwnd, minimized = max(candidates, key=lambda candidate: candidate[0])
            result[index] = (entry["exe"], hwnd, minimized)
    return result

def sessions(exe):
    found = []
    for s in AudioUtilities.GetAllSessions():
        try:
            if s.Process and s.Process.name().casefold() == exe.casefold(): found.append(s)
        except (psutil.Error, OSError): continue
    return found

class Bar(QtWidgets.QWidget):
    def __init__(self, entry):
        super().__init__(None, QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowDoesNotAcceptFocus)
        self.entry = entry
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground)
        self.setFixedSize(48, 210)
        self.setToolTip(entry["name"])
        self.setStyleSheet("""
            QFrame#panel { background-color: rgba(29, 32, 40, 245); border: 1px solid #59616e; border-radius: 12px; }
            QLabel { color: #eff3f8; background: transparent; border: none; }
            QLabel#name { color: #c6d0dd; font-size: 10px; font-weight: 600; }
            QLabel#value { color: #edf4fc; font-size: 11px; font-weight: 600; }
            QPushButton#mute { color: #d7e4f3; background: #3a4658; border: none; border-radius: 7px; font-size: 10px; padding: 2px; }
            QPushButton#mute:hover { background: #536a86; }
            QPushButton#mute:disabled { color: #7b8490; background: #333942; }
            QSlider { background: transparent; }
            QSlider::groove:vertical { background: #505b6c; width: 5px; border-radius: 2px; }
            QSlider::sub-page:vertical { background: #505b6c; border-radius: 2px; }
            QSlider::add-page:vertical { background: #79baff; border-radius: 2px; }
            QSlider::handle:vertical { background: #f4f8ff; border: 1px solid #c5ddf9; height: 12px; margin: 0 -5px; border-radius: 7px; }
            QSlider::handle:vertical:hover { background: #cfe8ff; }
        """)
        outer=QtWidgets.QVBoxLayout(self); outer.setContentsMargins(0,0,0,0)
        panel=QtWidgets.QFrame(); panel.setObjectName("panel"); outer.addWidget(panel)
        lay=QtWidgets.QVBoxLayout(panel); lay.setContentsMargins(4,8,4,8); lay.setSpacing(5)
        short = "QQ" if entry["exe"].casefold()=="qq.exe" else "UU" if entry["exe"].casefold()=="gameviewer.exe" else entry["name"][:3]
        self.label=QtWidgets.QLabel(short); self.label.setObjectName("name"); self.label.setAlignment(QtCore.Qt.AlignCenter); self.label.setFixedHeight(15)
        self.slider=QtWidgets.QSlider(QtCore.Qt.Vertical); self.slider.setRange(0,100); self.slider.valueChanged.connect(self.change)
        self.val=QtWidgets.QLabel("--"); self.val.setObjectName("value"); self.val.setAlignment(QtCore.Qt.AlignCenter); self.val.setFixedHeight(15)
        self.mute_button=QtWidgets.QPushButton("静音")
        self.mute_button.setObjectName("mute"); self.mute_button.setFixedSize(36, 23)
        self.mute_button.setEnabled(False); self.mute_button.clicked.connect(self.toggle_mute)
        lay.addWidget(self.label); lay.addWidget(self.slider,1,QtCore.Qt.AlignHCenter); lay.addWidget(self.val)
        lay.addWidget(self.mute_button,0,QtCore.Qt.AlignHCenter)
        self.last_error = ""
        self.last_audio_check = 0.0
        self.target_hwnd = None
    def set_mute_display(self, muted):
        self.mute_button.setText("恢复" if muted else "静音")
        self.mute_button.setToolTip("恢复声音" if muted else "静音")

    def toggle_mute(self):
        try:
            matches=sessions(self.entry["exe"])
            if not matches:
                self.mute_button.setEnabled(False)
                return
            target=not all(bool(session.SimpleAudioVolume.GetMute()) for session in matches)
            for session in matches: session.SimpleAudioVolume.SetMute(int(target), None)
            self.set_mute_display(target)
            self.last_audio_check=0.0
        except Exception:
            logging.exception("切换静音失败")

    def change(self, value):
        try:
            matches = sessions(self.entry["exe"])
            for s in matches: s.SimpleAudioVolume.SetMasterVolume(value / 100, None)
            self.val.setText(str(value) if matches else "--")
        except Exception: logging.exception("调整音量失败")
    def refresh(self, wins):
        candidates=[]
        for w in wins:
            if w[2].casefold()!=self.entry["exe"].casefold() or self.entry["title"].casefold() not in w[1].casefold(): continue
            bounds=wintypes.RECT()
            if u.GetWindowRect(w[0], ctypes.byref(bounds)):
                width=bounds.right-bounds.left; height=bounds.bottom-bounds.top
                if width >= 200 and height >= 120: candidates.append((width*height,w))
        match=max(candidates,key=lambda item:item[0])[1] if candidates else None
        if not match: self.target_hwnd=None; self.hide(); return
        hwnd=match[0]; self.target_hwnd=hwnd
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd): self.hide(); return
        rect=wintypes.RECT()
        result=ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect))
        if result != 0 and not u.GetWindowRect(hwnd, ctypes.byref(rect)): self.hide(); return
        screen=QtGui.QGuiApplication.screenAt(QtCore.QPoint(rect.left, rect.top)) or QtGui.QGuiApplication.primaryScreen()
        area=screen.availableGeometry()
        x=rect.left-self.width()-2
        if x < area.left(): x=rect.right+2
        if x+self.width()>area.right()+1: x=max(area.left(), rect.left)
        y=max(area.top(), min(rect.top, area.bottom()-self.height()+1))
        if self.pos()!=QtCore.QPoint(x,y): self.move(x,y)
        if not self.isVisible(): self.show()
        bar_hwnd=int(self.winId())
        if int(u.GetWindow(wintypes.HWND(bar_hwnd), 3) or 0) != hwnd:
            # Position the bar immediately below its host without activating either.
            if not u.SetWindowPos(wintypes.HWND(bar_hwnd), wintypes.HWND(hwnd), 0, 0, 0, 0, 0x0013):
                logging.warning("无法同步窗口层级: %s", ctypes.get_last_error())
        if time.monotonic() - self.last_audio_check < 0.5: return
        self.last_audio_check=time.monotonic()
        try:
            ss=sessions(self.entry["exe"])
            if ss:
                self.mute_button.setEnabled(True)
                self.set_mute_display(all(bool(session.SimpleAudioVolume.GetMute()) for session in ss))
                v=round(ss[0].SimpleAudioVolume.GetMasterVolume()*100)
                if not self.slider.isSliderDown():
                    self.slider.blockSignals(True); self.slider.setValue(v); self.slider.blockSignals(False)
                self.slider.setEnabled(True); self.val.setText(str(self.slider.value()) if self.slider.isSliderDown() else str(v))
            else:
                self.slider.setEnabled(False); self.mute_button.setEnabled(False); self.val.setText("--")
        except Exception as e:
            self.slider.setEnabled(False); self.mute_button.setEnabled(False); self.val.setText("--")
            if str(e)!=self.last_error: logging.exception("读取音量失败"); self.last_error=str(e)

class Main(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("窗口音量条"); self.resize(660,420)
        try:
            self.entries=json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else DEFAULT.copy()
            if not isinstance(self.entries,list): raise ValueError("invalid config")
        except Exception:
            logging.exception("读取配置失败"); self.entries=DEFAULT.copy()
        self.bars=[]
        layout=QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel("选择正在运行的窗口添加音量条。播放声音后才能读取对应音频会话。"))
        self.table=QtWidgets.QTableWidget(0,3); self.table.setHorizontalHeaderLabels(["名称","应用进程","窗口标题包含"])
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows); self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        layout.addWidget(self.table)
        row=QtWidgets.QHBoxLayout()
        for title,fn in [("添加窗口",self.add),("编辑",self.edit),("删除",self.remove),("刷新窗口列表",self.update_list)]:
            b=QtWidgets.QPushButton(title); b.clicked.connect(fn); row.addWidget(b)
        layout.addLayout(row)
        layout.addWidget(QtWidgets.QLabel("音量条跟随可见的目标窗口；双击托盘图标打开设置。"))
        self.tray=QtWidgets.QSystemTrayIcon(self)
        self.tray.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_MediaVolume)); self.tray.setToolTip("窗口音量条")
        menu=QtWidgets.QMenu(self); menu.addAction("打开设置",self.show_settings); menu.addAction("退出",QtWidgets.QApplication.quit)
        self.tray.setContextMenu(menu); self.tray.activated.connect(lambda why: self.show_settings() if why==QtWidgets.QSystemTrayIcon.DoubleClick else None); self.tray.show()
        self.cached_windows=[]; self.last_window_scan=0.0
        self.auto_volume=AutoVolume(); self.last_auto_scan=0.0
        self.timer=QtCore.QTimer(self); self.timer.setTimerType(QtCore.Qt.PreciseTimer); self.timer.timeout.connect(self.tick); self.timer.start(25)
        self.rebuild()
        self.event_callback=WinEventProc(self.on_window_event)
        self.event_hooks=[]
        for event in (0x800B, 0x0003):
            hook=u.SetWinEventHook(event,event,None,self.event_callback,0,0,0x0000)
            if hook: self.event_hooks.append(hook)
            else: logging.warning("无法注册窗口事件: %s", event)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.unhook)
    def on_window_event(self, hook, event, hwnd, object_id, child_id, thread, timestamp):
        if event == 0x800B and object_id == 0 and child_id == 0:
            for bar in self.bars:
                if bar.target_hwnd == hwnd:
                    bar.refresh(self.cached_windows)
        elif event == 0x0003:
            for bar in self.bars: bar.refresh(self.cached_windows)
    def unhook(self):
        for hook in self.event_hooks: u.UnhookWinEvent(hook)
        self.event_hooks.clear()
    def show_settings(self):
        self.showNormal(); self.raise_(); self.activateWindow()
    def closeEvent(self,event):
        event.ignore(); self.hide()
    def save(self):
        CONFIG.write_text(json.dumps(self.entries,ensure_ascii=False,indent=2),encoding="utf-8")
        self.rebuild()
    def rebuild(self):
        for b in self.bars: b.close(); b.deleteLater()
        self.bars=[Bar(e) for e in self.entries]
        self.auto_volume=AutoVolume(); self.last_auto_scan=0.0
        self.update_list()
    def update_list(self):
        self.table.setRowCount(len(self.entries))
        for i,e in enumerate(self.entries):
            for j,k in enumerate(("name","exe","title")): self.table.setItem(i,j,QtWidgets.QTableWidgetItem(e[k]))
    def add(self):
        ws=windows()
        if not ws: QtWidgets.QMessageBox.information(self,"添加窗口","没有找到可选择的窗口。"); return
        labels=[f"{t}  [{e}]" for _,t,e in ws]
        chosen,ok=QtWidgets.QInputDialog.getItem(self,"添加窗口","选择要跟随的窗口：",labels,0,False)
        if not ok:return
        _,title,exe=ws[labels.index(chosen)]
        self.edit_entry({"name":exe.removesuffix(".exe"),"exe":exe,"title":title},None)
    def edit(self):
        i=self.table.currentRow()
        if i>=0:self.edit_entry(dict(self.entries[i]),i)
    def edit_entry(self,entry,index):
        dialog=QtWidgets.QDialog(self); dialog.setWindowTitle("设置窗口"); form=QtWidgets.QFormLayout(dialog)
        name=QtWidgets.QLineEdit(entry["name"]); exe=QtWidgets.QLineEdit(entry["exe"]); title=QtWidgets.QLineEdit(entry["title"])
        form.addRow("音量条名称",name); form.addRow("声音进程名",exe); form.addRow("窗口标题包含",title)
        form.addRow(QtWidgets.QLabel("标题变化时可缩短关键词；留空会匹配该进程任意窗口。"))
        buttons=QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok|QtWidgets.QDialogButtonBox.Cancel); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); form.addRow(buttons)
        if dialog.exec() and name.text().strip() and exe.text().strip():
            data={"name":name.text().strip(),"exe":exe.text().strip(),"title":title.text().strip()}
            if index is None:self.entries.append(data)
            else:self.entries[index]=data
            self.save()
    def remove(self):
        i=self.table.currentRow()
        if i>=0: self.entries.pop(i); self.save()
    def tick(self):
        try:
            if time.monotonic()-self.last_window_scan >= 0.25:
                self.cached_windows=windows(); self.last_window_scan=time.monotonic()
            for b in self.bars:b.refresh(self.cached_windows)
            if time.monotonic()-self.last_auto_scan >= 0.5:
                self.last_auto_scan=time.monotonic()
                observations=matching_observations(self.entries, windows(include_minimized=True))
                self.auto_volume.update(observations, sessions)
        except Exception: logging.exception("刷新窗口失败")

if __name__=="__main__":
    logging.info("启动")
    app=QtWidgets.QApplication(sys.argv); app.setQuitOnLastWindowClosed(False)
    lock=QtCore.QSharedMemory("WindowVolumeBar-SingleInstance")
    if not lock.create(1): sys.exit(0)
    m=Main()
    if "--background" not in sys.argv:m.show()
    sys.exit(app.exec())




