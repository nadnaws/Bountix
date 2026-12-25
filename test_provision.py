import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import bountix
import provision as setup


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for p in [patch.object(setup, 'STATE', self.root/'setup.json'),
                  patch.object(bountix, 'CONFIG', self.root/'config.json'),
                  patch.dict(bountix.cfg, qb="http://127.0.0.1:8080", clear=True)]:
            p.start()
            self.addCleanup(p.stop)
        self.state = dict(auto_password='auto-test', password='qb-test', salt='aa',
                          verifier='fixture', origin=setup.LOCAL)
        self.client = dict(id=1, name='Bountix', type='QBITTORRENT', enabled=True)

    def test_private_default_and_resume(self):
        with patch('builtins.input', side_effect=['y', '']), patch.object(setup, 'check_ports'), \
             patch('getpass.getpass', return_value='fixture-only-pass'):
            setup.prepare()
            initial = setup.STATE.read_text()
            setup.prepare()
        self.assertEqual(initial, setup.STATE.read_text())
        self.assertNotIn('fixture-only-pass', initial)
        state = json.loads(initial)
        self.assertEqual(state['origin'], setup.LOCAL)
        self.assertNotEqual(state['password'], state['auto_password'])
        self.assertEqual(setup.STATE.stat().st_mode & 0o777, 0o600)

    def test_reject_unsafe_host(self):
        self.assertEqual(setup.public_host('Seed.Example.org'), 'seed.example.org')
        self.assertEqual(setup.public_host('1.1.1.1'), '1.1.1.1')
        for value in ['0.0.0.0','127.0.0.1','10.0.0.1', '224.0.0.1', '::1', 'foo;return 200',
                      'seed.org\nserver', 'https://seed.org', '-x.com', 'x.org:443', 'a.b/']:
            with self.assertRaises(ValueError, msg=value):
                setup.public_host(value)

    def test_no_public_access_without_confirmation(self):
        with patch('builtins.input', side_effect=['seed.example.org', 'n', '']), \
             patch.object(setup, 'check_ports'), patch.object(Path, 'exists', return_value=False):
            self.assertEqual(setup.choose_origin(), setup.LOCAL)

    def test_password_format(self):
        conf = setup.qb_config('fixture')
        self.assertIn(r'WebUI\Address=127.0.0.1', conf)
        self.assertIn(r'WebUI\LocalHostAuth=true', conf)
        self.assertNotIn('fixture', conf)
        pair = conf.split('@ByteArray(')[1].split(')')[0].split(':')
        salt, key = [base64.b64decode(v, validate=True) for v in pair]
        self.assertEqual(len(salt), 16)
        self.assertEqual(key, hashlib.pbkdf2_hmac('sha512', b'fixture', salt, 100000, 64))

    def test_fresh_link(self):
        api = Mock(side_effect=[None, {}, None, {'key':'test-token'}, None, {}])
        with patch.object(setup, 'session_api', return_value=api), \
             patch('socket.create_connection'), patch.object(bountix.Qbit, 'call', return_value='4.6.3'), \
             patch.object(bountix, 'autobrr', side_effect=[[],[self.client],[],{'data':[]}]):
            setup.link(self.state)
        self.assertEqual([args.args[0] for args in api.call_args_list],
                         ['auth/onboard','auth/onboard','auth/login','keys','downloaders/test','downloaders'])
        self.assertEqual(api.call_args_list[3].args[1]['scopes'], ['downloaders:read','filters:write','releases:read'])
        self.assertEqual(api.call_args_list[-1].args[1]['password'], 'qb-test')
        cfg = json.loads(bountix.CONFIG.read_text())
        self.assertNotIn('auto_password', cfg)
        self.assertEqual(cfg['token'], 'test-token')
        self.assertEqual(bountix.CONFIG.stat().st_mode & 0o777, 0o600)

    def test_retry_reuses_account_token_and_client(self):
        api = Mock(side_effect=[HTTPError('',503,'',{},None),None])
        self.state['token'] = 'previous'
        with patch.object(bountix, 'autobrr', side_effect=[[self.client],[self.client],[],[]]):
            setup.connect(self.state, api)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(api.call_args.args[0], 'auth/login')
        self.assertEqual(bountix.cfg['token'], 'previous')

    def test_login_denied_never_replaces_account(self):
        api = Mock(side_effect=[HTTPError('',503,'',{},None),HTTPError('',403,'',{},None)])
        with self.assertRaises(HTTPError):
            setup.connect(self.state, api)
        self.assertEqual([a.args[0] for a in api.call_args_list], ['auth/onboard','auth/login'])
        self.assertFalse(bountix.CONFIG.exists())

    def test_failed_connection_is_not_registered(self):
        api = Mock(side_effect=[None, {}, None, {'data':{'key':'test-token'}},HTTPError('',400,'',{},None)])
        with patch.object(bountix, 'autobrr', return_value=[]), self.assertRaises(HTTPError):
            setup.connect(self.state, api)
        self.assertEqual(api.call_args.args[0], 'downloaders/test')
        self.assertEqual(json.loads(setup.STATE.read_text())['token'], 'test-token')
        self.assertFalse(bountix.CONFIG.exists())
