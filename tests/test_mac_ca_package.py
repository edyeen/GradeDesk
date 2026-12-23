"""Build and profile isolation checks that can also run without a Mac."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.classrooms import register_path
from core.local_preferences import _keychain_account
from scripts.check_mac_ca import clean_environment


class MacCertificatePackage(unittest.TestCase):
    def test_dedicated_app_and_test_profile(self):
        base = Path(__file__).resolve().parents[1] / 'desktop' / 'src-tauri'
        normal = json.loads((base / 'tauri.conf.json').read_text('utf-8'))
        test = json.loads((base / 'tauri.mac-ca-test.conf.json').read_text('utf-8'))
        self.assertNotEqual(normal['identifier'], test['identifier'])
        self.assertNotEqual(normal['productName'], test['productName'])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ), patch.object(
                Path, 'home', return_value=Path(tmp)), patch.object(sys, 'argv', ['backend']), patch(
                'server.main.main') as main:
            os.environ['LOCALAPPDATA'] = tmp
            previous = register_path().with_name('local_preferences.json')
            runpy.run_module('scripts.mac_ca_test_backend', run_name='__main__')
            current = Path(tmp) / 'Library' / 'Application Support' / test['identifier'] / 'GradeDesk'
            main.assert_called_once_with(['--data-dir', str(current)])
            self.assertEqual(register_path().parent, current)
            self.assertNotEqual(_keychain_account(previous), _keychain_account(current / previous.name))
            self.assertFalse(previous.exists())

    def test_smoke_environment_does_not_inherit_login_overrides(self):
        inherited = dict(SSL_CERT_FILE='/old/app/cacert.pem', SSL_CERT_DIR='/old/dir',
                         REQUESTS_CA_BUNDLE='/old/request', CURL_CA_BUNDLE='/old/curl')
        with patch.dict(os.environ, inherited):
            child = clean_environment('temporary-home', 'local-test')
            for key, original in inherited.items():
                self.assertNotIn(key, child)
                self.assertEqual(os.environ[key], original)
            self.assertEqual(child['HOME'], 'temporary-home')
            self.assertEqual(child['NO_PROXY'], '*')
