import sys
import types
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric import padding, rsa

from frappe_rahkaran.auth.crypto import encrypt_password
from frappe_rahkaran.auth.session_login import login
from frappe_rahkaran.client.exceptions import (
    AuthenticationError,
    RahkaranConnectionError,
    RahkaranResponseError,
)
from frappe_rahkaran.client.http_client import _request_once, request_report
from frappe_rahkaran.reporting.report_client import read_report


class TestRahkaranCrypto(unittest.TestCase):
    def test_encrypts_exact_session_password_payload_with_pkcs1_v15(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = private.public_key().public_numbers()
        modulus = public.n.to_bytes((public.n.bit_length() + 7) // 8, "big").hex()
        exponent = public.e.to_bytes((public.e.bit_length() + 7) // 8, "big").hex()
        ciphertext = encrypt_password("S-01", "secret", modulus, exponent)
        self.assertEqual(ciphertext, ciphertext.upper())
        plaintext = private.decrypt(bytes.fromhex(ciphertext), padding.PKCS1v15())
        self.assertEqual(plaintext, b"S-01--secret")


class TestSessionLoginContract(unittest.TestCase):
    @patch("frappe_rahkaran.auth.session_login.requests.Session")
    def test_two_step_login_posts_reference_payload_and_keeps_cookie(self, session_factory):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = private.public_key().public_numbers()
        modulus = public.n.to_bytes((public.n.bit_length() + 7) // 8, "big").hex()
        exponent = public.e.to_bytes((public.e.bit_length() + 7) // 8, "big").hex()
        challenge, authenticated = Mock(), Mock()
        challenge.ok = authenticated.ok = True
        challenge.json.return_value = {"id": "SID", "M": modulus, "E": exponent}
        challenge.headers = {"Set-Cookie": "challenge=abc; Path=/"}
        challenge.raw.headers.getlist.return_value = ["challenge=abc; Path=/"]
        authenticated.headers = {"Set-Cookie": "rahkaran-session=xyz; Path=/"}
        authenticated.raw.headers.getlist.return_value = ["rahkaran-session=xyz; Path=/"]
        http = session_factory.return_value
        http.get.return_value, http.post.return_value = challenge, authenticated
        result = login("https://rahkaran.example", "operator", "secret", http=http)
        self.assertEqual(result["cookie"], "rahkaran-session=xyz")
        self.assertEqual(
            http.get.call_args.args[0],
            "https://rahkaran.example/Framework/Services/AuthenticationService.svc/Session",
        )
        kwargs = http.post.call_args.kwargs
        self.assertEqual(kwargs["json"]["sessionId"], "SID")
        self.assertEqual(kwargs["json"]["username"], "operator")
        self.assertEqual(kwargs["headers"]["Cookie"], "challenge=abc")
        self.assertEqual(
            private.decrypt(bytes.fromhex(kwargs["json"]["password"]), padding.PKCS1v15()),
            b"SID--secret",
        )
        self.assertFalse(kwargs["allow_redirects"])

    @patch("frappe_rahkaran.auth.session_login.requests.Session")
    def test_missing_cookie_fails_closed(self, session_factory):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = private.public_key().public_numbers()
        modulus = public.n.to_bytes((public.n.bit_length() + 7) // 8, "big").hex()
        exponent = public.e.to_bytes((public.e.bit_length() + 7) // 8, "big").hex()
        response = Mock(ok=True)
        response.json.return_value = {"sessionId": "s", "rsa": {"M": modulus, "E": exponent}}
        response.headers = {}
        response.raw.headers.getlist.return_value = []
        http = session_factory.return_value
        http.get.return_value = response
        http.post.return_value = Mock(
            ok=True, headers={}, raw=Mock(headers=Mock(getlist=Mock(return_value=[])))
        )
        with self.assertRaises(AuthenticationError):
            login("https://rahkaran.example", "u", "p", http=http)

    @patch("frappe_rahkaran.auth.session_login.requests.Session")
    def test_401_credentials_error_is_sanitized(self, session_factory):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = private.public_key().public_numbers()
        modulus = public.n.to_bytes((public.n.bit_length() + 7) // 8, "big").hex()
        exponent = public.e.to_bytes((public.e.bit_length() + 7) // 8, "big").hex()
        challenge = Mock(ok=True)
        challenge.json.return_value = {"id": "SID", "M": modulus, "E": exponent}
        challenge.headers = {}
        challenge.raw.headers.getlist.return_value = []
        rejected = Mock(ok=False, status_code=401, text="password=secret")
        rejected.headers = {}
        rejected.raw.headers.getlist.return_value = []
        http = session_factory.return_value
        http.get.return_value, http.post.return_value = challenge, rejected
        with self.assertRaises(AuthenticationError) as raised:
            login("https://rahkaran.example", "u", "secret", http=http)
        self.assertNotIn("secret", str(raised.exception))


class TestReportingContract(unittest.TestCase):
    @patch("frappe_rahkaran.reporting.report_client.request_report")
    def test_accepts_generic_sections_without_assuming_column_names(self, request_report):
        request_report.return_value = [
            {
                "Title": "Employees",
                "Headers": {"A": "ID", "B": "Name"},
                "Rows": [{"A": "0012", "B": "Example"}],
            }
        ]
        section = read_report("/DataSources/example")
        self.assertEqual(section[0]["rows"][0]["A"], "0012")
        self.assertEqual([column["name"] for column in section[0]["columns"]], ["A", "B"])

    @patch("frappe_rahkaran.reporting.report_client.request_report")
    def test_rejects_bad_schema_and_oversized_sections(self, request_report):
        request_report.return_value = [{"Title": "x", "Headers": {}, "Rows": []}]
        with self.assertRaises(RahkaranResponseError):
            read_report("/DataSources/example")
        request_report.return_value = [{"Title": "x", "Headers": {"A": "A"}, "Rows": [{"B": 1}]}]
        with self.assertRaises(RahkaranResponseError):
            read_report("/DataSources/example")


class TestApiClient(unittest.TestCase):
    def setUp(self):
        self.settings = Mock(base_url="https://rahkaran.example")
        manager = types.ModuleType("frappe_rahkaran.auth.session_manager")
        manager.get_session = Mock(side_effect=[{"cookie": "old=1"}, {"cookie": "new=2"}])
        manager.invalidate = Mock()
        self.manager = manager
        self.modules = patch.dict(sys.modules, {manager.__name__: manager})
        self.modules.start()
        self.get_single = patch("frappe.get_single", return_value=self.settings)
        self.get_single.start()
        self.addCleanup(self.modules.stop)
        self.addCleanup(self.get_single.stop)

    def test_401_reauthenticates_and_retries_once_with_new_cookie(self):
        request = Mock(side_effect=[(401, None), (200, "[]")])
        self.assertEqual(request_report("/DataSources/r", http_request=request), [])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[0].args[1], "old=1")
        self.assertEqual(request.call_args_list[1].args[1], "new=2")
        self.manager.invalidate.assert_called_once_with()

    def test_repeated_403_fails_after_one_reauthentication(self):
        request = Mock(side_effect=[(403, None), (403, None)])
        with self.assertRaises(AuthenticationError):
            request_report("/DataSources/r", http_request=request)
        self.assertEqual(request.call_count, 2)

    def test_temporary_gateway_error_is_retried_with_a_bound(self):
        request = Mock(side_effect=[(503, None), (200, "[]")])
        self.assertEqual(request_report("/DataSources/r", http_request=request), [])
        self.assertEqual(request.call_count, 2)

    @patch(
        "frappe_rahkaran.client.http_client.requests.post",
        side_effect=__import__("requests").Timeout,
    )
    def test_timeout_is_redacted_and_translated(self, _post):
        with self.assertRaises(RahkaranConnectionError):
            _request_once("https://rahkaran.example/report", "secret-cookie", "/DataSources/r")

    @patch("frappe_rahkaran.client.http_client.requests.post")
    def test_report_response_size_is_capped(self, post):
        response = Mock(status_code=200, ok=True, encoding="utf-8")
        response.headers = {"Content-Length": str(8 * 1024 * 1024 + 1)}
        post.return_value.__enter__.return_value = response
        with self.assertRaises(RahkaranResponseError):
            _request_once("https://rahkaran.example/report", "cookie=x", "/DataSources/r")


class TestSessionManager(unittest.TestCase):
    def setUp(self):
        class FakeCache:
            value = None

            def get_value(self, key):
                return self.value

            def set_value(self, key, value, expires_in_sec=None):
                self.value = value

            def delete_value(self, key):
                self.value = None

            def lock(self, *args, **kwargs):
                class Lock:
                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        return False

                return Lock()

        self.cache = FakeCache()
        self.settings = Mock(enabled=1, base_url="https://rahkaran.example", username="u")
        self.settings.get_password.return_value = "secret"
        self.cache_patch = patch("frappe.cache", return_value=self.cache)
        self.settings_patch = patch("frappe.get_single", return_value=self.settings)
        self.cache_patch.start()
        self.settings_patch.start()
        self.addCleanup(self.cache_patch.stop)
        self.addCleanup(self.settings_patch.stop)

    @patch("frappe_rahkaran.auth.session_manager.login")
    def test_expiring_cache_renews_and_forced_login_bypasses_old_session(self, login):
        from frappe_rahkaran.auth.session_manager import get_session

        now = datetime(2026, 12, 13, 10, 0, 0)
        clock = patch("frappe_rahkaran.auth.session_manager.now_datetime", return_value=now)
        clock.start()
        self.addCleanup(clock.stop)
        login.side_effect = [{"cookie": "first=1"}, {"cookie": "second=2"}]
        first = get_session()
        self.assertEqual(first["cookie"], "first=1")
        self.assertEqual(first["expires_at"], str(now + timedelta(minutes=30)))
        second = get_session(force=True)
        self.assertEqual(second["cookie"], "second=2")
        self.assertEqual(login.call_count, 2)

    @patch("frappe_rahkaran.auth.session_manager.login")
    def test_session_near_expiration_is_renewed(self, login):
        from frappe_rahkaran.auth.session_manager import get_session

        now = datetime(2026, 12, 13, 10, 0, 0)
        clock = patch("frappe_rahkaran.auth.session_manager.now_datetime", return_value=now)
        clock.start()
        self.addCleanup(clock.stop)
        self.cache.value = {"cookie": "old=1", "expires_at": str(now + timedelta(seconds=30))}
        login.return_value = {"cookie": "fresh=2"}
        self.assertEqual(get_session()["cookie"], "fresh=2")
        login.assert_called_once()


if __name__ == "__main__":
    unittest.main()
