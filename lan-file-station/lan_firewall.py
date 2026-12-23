"""Explicit, narrowly scoped Windows Defender Firewall authorization."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import ntpath
import subprocess
import sys


class FirewallAuthorizationError(RuntimeError):
    pass


def encode_command(script: str) -> str:
    # Windows PowerShell's -EncodedCommand accepts UTF-16LE.
    return base64.b64encode(script.encode('utf-16-le')).decode('ascii')


def ps_literal(value: str) -> str:
    encoded = base64.b64encode(value.encode('utf-8')).decode('ascii')
    return "([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + encoded + "')))"


def rule_script(program: str, port: int) -> str:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Invalid TCP port')
    if not ntpath.isabs(program) or not program.lower().endswith('.exe'):
        raise ValueError('Expected the absolute path to the listening executable')
    suffix = hashlib.sha256(ntpath.normcase(program).encode('utf-8')).hexdigest()[:24]
    # Include the port so rerunning the button is idempotent without affecting
    # other installations or unrelated firewall rules.
    name = f'LANTransfer-{suffix}-TCP-{port}'
    return f"""
$ErrorActionPreference = 'Stop'
try {{
    $name = {ps_literal(name)}
    $scope = @{{
        Direction = 'Inbound'
        Action = 'Allow'
        Enabled = 'True'
        Profile = 'Any'
        Protocol = 'TCP'
        LocalPort = '{port}'
        RemoteAddress = 'LocalSubnet'
        Program = {ps_literal(program)}
        EdgeTraversalPolicy = 'Block'
    }}
    $existing = Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue
    if ($existing) {{
        Set-NetFirewallRule -PolicyStore PersistentStore -Name $name @scope | Out-Null
    }} else {{
        New-NetFirewallRule -PolicyStore PersistentStore -Name $name -DisplayName 'LAN Transfer (TCP {port})' @scope | Out-Null
    }}
    $active = Get-NetFirewallRule -PolicyStore ActiveStore -Name $name -ErrorAction Stop
    if (-not $active -or $active.Enabled -ne 'True') {{ exit 3 }}
    exit 0
}} catch {{
    exit 3
}}
"""


def _windows_paths() -> tuple[str, str]:
    # In a venv the actual socket-owning process may be the base pythonw.exe,
    # not sys.executable (the redirector). Query the running process image.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    image = ctypes.create_unicode_buffer(32768)
    length = kernel.GetModuleFileNameW(None, image, len(image))
    if not length or length >= len(image):
        raise ctypes.WinError(ctypes.get_last_error())
    system = ctypes.create_unicode_buffer(32768)
    length = kernel.GetSystemDirectoryW(system, len(system))
    if not length or length >= len(system):
        raise ctypes.WinError(ctypes.get_last_error())
    powershell = ntpath.join(system.value, 'WindowsPowerShell', 'v1.0', 'powershell.exe')
    return image.value, powershell


def authorize_firewall(port: int) -> None:
    """Request elevation only for the firewall operation; wait for its result."""
    if sys.platform != 'win32':
        raise FirewallAuthorizationError('此功能仅支持 Windows。')
    program, powershell = _windows_paths()
    inner = encode_command(rule_script(program, port))
    # The unelevated launcher propagates the elevated child's exit status.
    # Neither shell=True nor user-provided commands are used.
    outer = f"""
$ErrorActionPreference = 'Stop'
try {{
    $process = Start-Process -FilePath {ps_literal(powershell)} -ArgumentList '-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {inner}' -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    exit $process.ExitCode
}} catch {{
    $errorObject = $_.Exception
    while ($errorObject) {{
        if ($errorObject -is [System.ComponentModel.Win32Exception] -and $errorObject.NativeErrorCode -eq 1223) {{ exit 2 }}
        $errorObject = $errorObject.InnerException
    }}
    exit 4
}}
"""
    result = subprocess.run(
        [powershell, '-NoProfile', '-NonInteractive', '-EncodedCommand', encode_command(outer)],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode == 2:
        raise FirewallAuthorizationError('已取消管理员授权；可以再次点击按钮重试。')
    if result.returncode == 3:
        raise FirewallAuthorizationError('无法添加生效的防火墙规则，请检查系统防火墙服务或管理员策略。')
    if result.returncode != 0:
        raise FirewallAuthorizationError(f'防火墙授权未完成（错误代码 {result.returncode}），请确认具有管理员权限。')
