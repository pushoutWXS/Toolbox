from pathlib import Path
import base64
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lan_firewall as firewall


class TestFirewall(unittest.TestCase):
    def test_rule_is_scoped_and_idempotent(self):
        program = r"C:\Users\Test's PC\LANTransfer.exe"
        script = firewall.rule_script(program, 8766)
        for value in ("Profile = 'Any'", "Action = 'Allow'", "Direction = 'Inbound'",
                      "Protocol = 'TCP'", "LocalPort = '8766'", "RemoteAddress = 'LocalSubnet'",
                      "EdgeTraversalPolicy = 'Block'", base64.b64encode(program.encode("utf-8")).decode("ascii"), 'Set-NetFirewallRule',
                      'New-NetFirewallRule', 'ActiveStore'):
            self.assertIn(value, script)
        self.assertEqual(script, firewall.rule_script(program, 8766))
        self.assertNotEqual(script, firewall.rule_script(program, 8767))

    def test_invalid_port(self):
        for invalid in (0, -1, 65536, '8765', True):
            with self.assertRaises(ValueError):
                firewall.rule_script(r'C:\LANTransfer.exe', invalid)

    def test_command_unicode(self):
        script = firewall.rule_script(r'C:\中文\LANTransfer.exe', 8765)
        self.assertEqual(base64.b64decode(firewall.encode_command(script)).decode('utf-16-le'), script)

    def test_result_handling(self):
        with patch.object(firewall.sys, 'platform', 'win32'), \
             patch.object(firewall, '_windows_paths', return_value=(r'C:\LANTransfer.exe', r'C:\Windows\powershell.exe')), \
             patch.object(firewall.subprocess, 'CREATE_NO_WINDOW', 0, create=True), \
             patch.object(firewall.subprocess, 'run') as run:
            run.return_value.returncode = 0
            firewall.authorize_firewall(8765)
            args = run.call_args.args[0]
            launcher = base64.b64decode(args[-1]).decode('utf-16-le')
            self.assertIn('-Verb RunAs', launcher)
            self.assertIn('-Wait -PassThru', launcher)
            for code in (2, 3, 4):
                run.return_value.returncode = code
                with self.assertRaises(firewall.FirewallAuthorizationError):
                    firewall.authorize_firewall(8765)


if __name__ == '__main__':
    unittest.main()
