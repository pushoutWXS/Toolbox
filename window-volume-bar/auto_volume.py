import logging

class AutoVolume:
    def __init__(self):
        self.windows = {}
        self.sequence = 0
        self.processes = {}

    def update(self, observations, get_sessions):
        # observations map stable configuration indices to (executable, hwnd, minimized).
        present = set(observations)
        for key in list(self.windows):
            if key not in present:
                del self.windows[key]
        for key, (exe, hwnd, minimized) in observations.items():
            state = (exe.casefold(), hwnd, bool(minimized))
            previous = self.windows.get(key)
            if previous is None or previous[0] != state:
                self.sequence += 1
                self.windows[key] = (state, self.sequence)

        winners = {}
        for state, sequence in self.windows.values():
            exe, hwnd, minimized = state
            if exe not in winners or sequence > winners[exe][0]:
                winners[exe] = (sequence, minimized)
        for exe in list(self.processes):
            if exe not in winners:
                del self.processes[exe]
        for exe, (sequence, minimized) in winners.items():
            record = self.processes.get(exe)
            if record is None or record["sequence"] != sequence:
                record = {"sequence": sequence, "volume": 0.15 if minimized else 0.80, "applied": set()}
                self.processes[exe] = record
                logging.info("窗口状态变化 %s -> %s", exe, "最小化 15%%" if minimized else "正常 80%%")
            try:
                current = get_sessions(exe)
                active = set()
                complete = True
                for session in current:
                    try:
                        key = session.InstanceIdentifier
                        if not key:
                            logging.warning("无法识别音频会话 %s，跳过", exe)
                            continue
                        active.add(key)
                        if key not in record["applied"]:
                            session.SimpleAudioVolume.SetMasterVolume(record["volume"], None)
                            record["applied"].add(key)
                    except Exception:
                        complete = False
                        logging.exception("自动调整音频会话失败 %s", exe)
                if complete: record["applied"].intersection_update(active)
            except Exception:
                logging.exception("读取自动音量会话失败 %s", exe)

