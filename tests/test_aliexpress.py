"""AliExpress DS authorisation tests. All AliExpress HTTP calls are mocked; nothing reaches the network."""
import hashlib
import hmac
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet

import app

SECRET = 'test-app-secret-xyz'
KEY = 'test-app-key'
REDIRECT = 'https://ledger.nerve-ai.co.uk/api/aliexpress/callback'
TOKENS = {'access_token': 'AE-ACCESS-1', 'refresh_token': 'AE-REFRESH-1', 'expires_in': 86400, 'refresh_expires_in': 172800,
          'user_nick': 'khurram_ds', 'seller_id': '200042362', 'account_platform': 'buyerApp', 'account': 'private@example.com', 'code': '0', 'request_id': 'r1'}


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status
    def json(self):
        return self.payload


class AliExpressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = app.DB_PATH
        app.DB_PATH = os.path.join(self.tmp.name, 'test.sqlite')
        self.env = mock.patch.dict(os.environ, {
            'TOKEN_ENCRYPTION_KEY': Fernet.generate_key().decode(), 'ALIEXPRESS_APP_KEY': KEY, 'ALIEXPRESS_APP_SECRET': SECRET,
            'ALIEXPRESS_REDIRECT_URI': REDIRECT, 'ALIEXPRESS_STORE_IDS': '5',
            'DEMO_MANAGER_USERNAME': 'manager@test.local', 'DEMO_CLIENT_USERNAME': 'client@test.local', 'DEMO_MANAGER_PASSWORD': 'manager-test-password',
            'DEMO_CLIENT_PASSWORD': 'client-test-password', 'DEMO_PARTNER_USERNAME': 'partner@test.local', 'DEMO_PARTNER_PASSWORD': 'partner-test-password'})
        self.env.start()
        app.init_db(); app.seed_demo_data(); app.seed_demo_users()
        with app.db() as c:
            # Store 5 = Khurram (enabled by id), store 6 = another eBay store (not enabled).
            c.execute("INSERT INTO demo_stores(id,name,currency,share,source) VALUES(5,'khurrama98','GBP','60','ebay')")
            c.execute("INSERT INTO demo_stores(id,name,currency,share,source) VALUES(6,'jawad','GBP','30','ebay')")
            c.execute("INSERT INTO demo_user_stores(user_id,store_id) SELECT id,5 FROM users WHERE username='manager@test.local'")
            c.execute("INSERT INTO demo_user_stores(user_id,store_id) SELECT id,6 FROM users WHERE username='manager@test.local'")
        self.client = app.app.test_client()
        self.calls = []
        self.responses = {}

    def tearDown(self):
        self.env.stop()
        app.DB_PATH = self.old_path
        self.tmp.cleanup()

    # ---------------------------------------------------------------- helpers
    def fake_post(self, url, data=None, timeout=None):
        self.calls.append((url, dict(data)))
        key = data.get('method') or urlparse(url).path.replace('/rest', '')
        r = self.responses.get(key)
        if r is None:
            raise AssertionError('unexpected AliExpress call ' + key)
        return r() if callable(r) else r

    def ok_responses(self):
        self.responses = {'/auth/token/create': Resp(dict(TOKENS)),
                          '/auth/token/refresh': Resp({**TOKENS, 'access_token': 'AE-ACCESS-2', 'refresh_token': 'AE-REFRESH-2'}),
                          app.AE_VERIFY_METHOD: Resp({'aliexpress_ds_member_benefit_get_response': {'rsp_code': '200', 'result': []}})}

    def login(self, username, password, client=None):
        cl = client or self.client
        with cl.session_transaction() as s:
            s.clear()
        cl.get('/login')
        with cl.session_transaction() as s:
            csrf = s['csrf']
        cl.post('/login', data={'csrf_token': csrf, 'username': username, 'password': password})
        with cl.session_transaction() as s:
            return s['csrf']

    def start(self, csrf, store_id=5, client=None):
        r = (client or self.client).post('/api/aliexpress/connect', json={'store_id': store_id}, headers={'X-CSRF-Token': csrf})
        return r

    def state_from(self, r):
        return parse_qs(urlparse(r.get_json()['url']).query)['state'][0]

    def row(self, store_id=5):
        with app.db() as c:
            r = c.execute('SELECT * FROM aliexpress_connections WHERE store_id=?', (store_id,)).fetchone()
        return dict(r) if r else None

    def connect_ok(self):
        self.ok_responses()
        csrf = self.login('manager@test.local', 'manager-test-password')
        state = self.state_from(self.start(csrf))
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            r = self.client.get(f'/api/aliexpress/callback?code=CODE-123&state={state}')
        return csrf, r

    # ---------------------------------------------------------------- tests
    def test_signature_matches_official_example(self):
        # docId 1366, System Interfaces example: secret "helloworld".
        with mock.patch.dict(os.environ, {'ALIEXPRESS_APP_SECRET': 'helloworld'}):
            sig = app.ae_sign({'app_key': '12345678', 'code': '3_500102_JxZ05Ux3cnnSSUm6dCxYg6Q26', 'sign_method': 'sha256', 'timestamp': '1517820392000'}, '/auth/token/create')
        self.assertEqual(sig, '35607762342831B6A417A0DED84B79C05FEFBF116969C48AD6DC00279A9F4D81')

    def test_successful_authorisation_flow(self):
        csrf = self.login('manager@test.local', 'manager-test-password')
        r = self.start(csrf)
        self.assertEqual(r.status_code, 200)
        u = urlparse(r.get_json()['url']); q = parse_qs(u.query)
        self.assertEqual(f'{u.scheme}://{u.netloc}{u.path}', 'https://api-sg.aliexpress.com/oauth/authorize')
        self.assertEqual((q['response_type'][0], q['force_auth'][0], q['client_id'][0], q['redirect_uri'][0]), ('code', 'true', KEY, REDIRECT))
        self.assertGreaterEqual(len(q['state'][0]), 40)
        with app.db() as c:  # only a hash of the state is stored
            self.assertIsNone(c.execute('SELECT 1 FROM aliexpress_oauth_states WHERE state_hash=?', (q['state'][0],)).fetchone())
        self.ok_responses()
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            cb = self.client.get(f"/api/aliexpress/callback?code=CODE-123&state={q['state'][0]}")
        self.assertEqual(cb.status_code, 302)
        self.assertEqual(cb.headers['Location'], '/#aliexpress')
        # token exchange: POST to documented endpoint, signed per docs, code in body not URL
        url, params = self.calls[0]
        self.assertEqual(url, 'https://api-sg.aliexpress.com/rest/auth/token/create')
        self.assertNotIn('CODE-123', url)
        signed = {k: v for k, v in params.items() if k != 'sign'}
        expect = hmac.new(SECRET.encode(), ('/auth/token/create' + ''.join(k + signed[k] for k in sorted(signed))).encode(), hashlib.sha256).hexdigest().upper()
        self.assertEqual(params['sign'], expect)
        self.assertEqual(params['code'], 'CODE-123')
        # verification: documented read-only DS method on /sync
        self.assertEqual(self.calls[1][0], 'https://api-sg.aliexpress.com/sync')
        self.assertEqual(self.calls[1][1]['method'], 'aliexpress.ds.member.benefit.get')
        row = self.row()
        self.assertEqual(row['status'], 'connected')
        self.assertIsNotNone(row['verified_at'])
        self.assertNotIn(b'AE-ACCESS-1', row['access_token'])  # encrypted at rest
        self.assertEqual(app.decrypt(row['access_token']), 'AE-ACCESS-1')
        self.assertEqual(row['ae_user_nick'], 'khurram_ds')
        st = self.client.get('/api/state').get_json()['aliexpress']['stores'][0]
        self.assertEqual((st['store_id'], st['state']), (5, 'connected'))
        body = self.client.get('/api/state').get_data(as_text=True)
        for secret in ('AE-ACCESS-1', 'AE-REFRESH-1', SECRET, 'private@example.com'):
            self.assertNotIn(secret, body)

    def test_not_marked_connected_when_verification_fails(self):
        self.ok_responses()
        self.responses[app.AE_VERIFY_METHOD] = Resp({'error_response': {'code': 'InsufficientPermission', 'msg': 'App has no DS permission'}})
        csrf = self.login('manager@test.local', 'manager-test-password')
        state = self.state_from(self.start(csrf))
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            self.client.get(f'/api/aliexpress/callback?code=C&state={state}')
        self.assertEqual(self.row()['status'], 'error')
        st = self.client.get('/api/state').get_json()['aliexpress']['stores'][0]
        self.assertEqual(st['state'], 'error')
        self.assertIn('InsufficientPermission', st['error'])

    def test_missing_invalid_expired_and_replayed_state(self):
        self.ok_responses()
        csrf = self.login('manager@test.local', 'manager-test-password')
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            self.assertEqual(self.client.get('/api/aliexpress/callback?code=C').status_code, 400)
            self.assertEqual(self.client.get('/api/aliexpress/callback?code=C&state=forged').status_code, 400)
            state = self.state_from(self.start(csrf))
            with app.db() as c:
                c.execute('UPDATE aliexpress_oauth_states SET expires_at=?', ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))
            r = self.client.get(f'/api/aliexpress/callback?code=C&state={state}')
            self.assertEqual(r.status_code, 400); self.assertIn(b'expired', r.data)
            self.assertEqual(self.calls, [])  # no token exchange attempted
            state = self.state_from(self.start(csrf))
            self.assertEqual(self.client.get(f'/api/aliexpress/callback?code=C&state={state}').status_code, 302)
            r = self.client.get(f'/api/aliexpress/callback?code=C2&state={state}')
            self.assertEqual(r.status_code, 400); self.assertIn(b'already used', r.data)
        self.assertEqual(len([c for c in self.calls if c[0].endswith('/auth/token/create')]), 1)

    def test_state_bound_to_user_and_session(self):
        self.ok_responses()
        csrf = self.login('manager@test.local', 'manager-test-password')
        state = self.state_from(self.start(csrf))
        # Same user, different browser session
        other = app.app.test_client()
        self.login('manager@test.local', 'manager-test-password', client=other)
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            self.assertEqual(other.get(f'/api/aliexpress/callback?code=C&state={state}').status_code, 403)
        # Different user (partner is a manager too)
        state = self.state_from(self.start(csrf))
        partner = app.app.test_client()
        self.login('partner@test.local', 'partner-test-password', client=partner)
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            self.assertEqual(partner.get(f'/api/aliexpress/callback?code=C&state={state}').status_code, 403)
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.row())

    def test_cross_account_and_role_restrictions(self):
        csrf = self.login('manager@test.local', 'manager-test-password')
        self.assertEqual(self.start(csrf, store_id=6).status_code, 403)   # not Khurram's store id
        self.assertEqual(self.start(csrf, store_id=1).status_code, 403)   # demo store
        with app.db() as c:  # enabled store the user has no access to
            c.execute("DELETE FROM demo_user_stores WHERE store_id=5")
        self.assertEqual(self.start(csrf, store_id=5).status_code, 404)
        self.assertEqual(self.client.post('/api/aliexpress/5/disconnect', headers={'X-CSRF-Token': csrf}).status_code, 404)
        # read-only client role
        ccsrf = self.login('client@test.local', 'client-test-password')
        self.assertEqual(self.start(ccsrf).status_code, 403)
        self.assertEqual(self.client.post('/api/aliexpress/5/disconnect', headers={'X-CSRF-Token': ccsrf}).status_code, 403)
        self.assertEqual(self.client.get('/api/aliexpress/callback?code=C&state=x').status_code, 403)
        self.assertNotIn('aliexpress', self.client.get('/api/state').get_json())
        # CSRF required, anonymous rejected
        self.assertEqual(self.client.post('/api/aliexpress/connect', json={'store_id': 5}).status_code, 400)
        anon = app.app.test_client()
        self.assertEqual(anon.get('/api/aliexpress/callback?code=C&state=x').status_code, 401)

    def test_store_scope_is_by_id_not_name(self):
        with app.db() as c:
            c.execute("UPDATE demo_stores SET name='Khurram' WHERE id=6")
        csrf = self.login('manager@test.local', 'manager-test-password')
        self.assertEqual(self.start(csrf, store_id=6).status_code, 403)
        names = [s['store_id'] for s in self.client.get('/api/state').get_json()['aliexpress']['stores']]
        self.assertEqual(names, [5])

    def test_provider_denial(self):
        csrf = self.login('manager@test.local', 'manager-test-password')
        state = self.state_from(self.start(csrf))
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            r = self.client.get(f'/api/aliexpress/callback?error=access_denied&state={state}')
        self.assertEqual(r.status_code, 400)
        self.assertIn(b'not granted', r.data)
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.row())

    def test_token_exchange_failure_is_safe(self):
        self.responses = {'/auth/token/create': Resp({'code': 'InvalidCode', 'message': 'code=CODE-123 is invalid', 'request_id': 'x'})}
        csrf = self.login('manager@test.local', 'manager-test-password')
        state = self.state_from(self.start(csrf))
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            r = self.client.get(f'/api/aliexpress/callback?code=CODE-123&state={state}')
        self.assertEqual(r.status_code, 502)
        self.assertNotIn(b'CODE-123', r.data)
        self.assertIn(b'InvalidCode', r.data)
        self.assertIsNone(self.row())
        # network error
        csrf = self.login('manager@test.local', 'manager-test-password')
        state = self.state_from(self.start(csrf))
        with mock.patch.object(app.requests, 'post', side_effect=app.requests.ConnectionError('boom')):
            r = self.client.get(f'/api/aliexpress/callback?code=CODE-123&state={state}')
        self.assertEqual(r.status_code, 502)
        self.assertIsNone(self.row())

    def test_refresh_when_near_expiry(self):
        self.connect_ok()
        with app.db() as c:
            c.execute('UPDATE aliexpress_connections SET access_expires=?', ((datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),))
        refresh_before = self.row()['refresh_expires']
        self.calls.clear()
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            tok = app.ae_access_token(5)
        self.assertEqual(tok, 'AE-ACCESS-2')
        self.assertEqual(self.calls[0][0], 'https://api-sg.aliexpress.com/rest/auth/token/refresh')
        self.assertEqual(self.calls[0][1]['refresh_token'], 'AE-REFRESH-1')
        row = self.row()
        self.assertEqual(app.decrypt(row['refresh_token']), 'AE-REFRESH-2')   # latest refresh token kept
        self.assertEqual(row['refresh_expires'], refresh_before)              # refresh lifetime not reset
        self.assertIsNone(row['refresh_lock_until'])
        # still valid now: no further refresh
        self.calls.clear()
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            self.assertEqual(app.ae_access_token(5), 'AE-ACCESS-2')
        self.assertEqual(self.calls, [])

    def test_concurrent_refresh_is_single_flight(self):
        self.connect_ok()
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with app.db() as c:  # another worker holds the refresh lease
            c.execute('UPDATE aliexpress_connections SET access_expires=?,refresh_lock_until=?', (past, (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()))
        self.calls.clear()
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            with self.assertRaises(app.AEError):
                app.ae_access_token(5)
        self.assertEqual(self.calls, [])

    def test_expired_and_not_refreshable_requires_reconnect(self):
        self.connect_ok()
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with app.db() as c:
            c.execute('UPDATE aliexpress_connections SET access_expires=?,refresh_expires=?', (past, past))
        with self.assertRaises(app.AEError):
            app.ae_access_token(5)
        st = self.client.get('/api/state').get_json()['aliexpress']['stores'][0]
        self.assertEqual(st['state'], 'expired')
        with app.db() as c:  # refresh_expires_in = 0 => docs say it cannot be refreshed
            c.execute('UPDATE aliexpress_connections SET refresh_expires=?,refreshable=0', ((datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),))
        self.assertEqual(self.client.get('/api/state').get_json()['aliexpress']['stores'][0]['state'], 'expired')

    def test_refresh_failure_marks_error(self):
        self.connect_ok()
        with app.db() as c:
            c.execute('UPDATE aliexpress_connections SET access_expires=?', ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),))
        self.responses['/auth/token/refresh'] = Resp({'code': 'IllegalRefreshToken', 'message': 'refresh_token=AE-REFRESH-1 bad'})
        with mock.patch.object(app.requests, 'post', side_effect=self.fake_post):
            with self.assertRaises(app.AEError):
                app.ae_access_token(5)
        row = self.row()
        self.assertEqual(row['status'], 'error')
        self.assertNotIn('AE-REFRESH-1', row['last_error'])
        self.assertIsNone(row['refresh_lock_until'])

    def test_secret_redaction(self):
        red = app.ae_redact(f'bad sign=ABCDEF code=XYZ access_token=T1 "refresh_token": "T2" secret {SECRET} key {KEY}')
        for s in ('ABCDEF', 'XYZ', 'T1', 'T2', SECRET, KEY):
            self.assertNotIn(s, red)
        rec = logging.LogRecord('werkzeug', logging.INFO, __file__, 1, '"%s" 302 -', ('GET /api/aliexpress/callback?code=SECRETCODE&state=S HTTP/1.1',), None)
        for f in logging.getLogger('werkzeug').filters:
            f.filter(rec)
        self.assertNotIn('SECRETCODE', rec.getMessage())
        self.assertIn('[redacted]', rec.getMessage())
        with open(os.path.join(app.ROOT, 'static', 'ebay.js')) as f:
            js = f.read()
        self.assertNotIn('ALIEXPRESS_APP_SECRET', js)

    def test_disconnect_removes_credentials(self):
        csrf, _ = self.connect_ok()
        with self.client.session_transaction() as s:
            csrf = s['csrf']
        r = self.client.post('/api/aliexpress/5/disconnect', headers={'X-CSRF-Token': csrf})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()['revoked_remotely'])
        self.assertIsNone(self.row())
        self.assertEqual(self.client.get('/api/state').get_json()['aliexpress']['stores'][0]['state'], 'disconnected')

    def test_unconfigured_cannot_start(self):
        csrf = self.login('manager@test.local', 'manager-test-password')
        with mock.patch.dict(os.environ, {'ALIEXPRESS_APP_SECRET': ''}):
            r = self.start(csrf)
        self.assertEqual(r.status_code, 400)
        self.assertIn('ALIEXPRESS_APP_SECRET', r.get_json()['error'])

    def test_ebay_tables_untouched(self):
        self.connect_ok()
        with app.db() as c:
            s = c.execute('SELECT connected,token,refresh_token FROM demo_stores WHERE id=5').fetchone()
        self.assertEqual((s['connected'], s['token'], s['refresh_token']), (0, None, None))


if __name__ == '__main__':
    unittest.main()
