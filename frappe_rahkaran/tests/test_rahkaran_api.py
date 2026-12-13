import sys
import types
import unittest
from unittest.mock import MagicMock, Mock, patch

import requests
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from frappe_rahkaran.auth.crypto import encrypt_password
from frappe_rahkaran.auth.session_login import login
from frappe_rahkaran.client.exceptions import AuthenticationError, ConnectionError, ResponseError
from frappe_rahkaran.client.http_client import REPORTING_PATH, request_json
from frappe_rahkaran.reporting.report_client import read_report


def rsa_parts(private):
	public = private.public_key().public_numbers()
	modulus = public.n.to_bytes((public.n.bit_length() + 7) // 8, "big").hex()
	exponent = public.e.to_bytes((public.e.bit_length() + 7) // 8, "big").hex()
	return modulus, exponent


def response(status=200, body=b"[]", headers=None):
	result = MagicMock(status_code=status, ok=200 <= status < 300, encoding="utf-8")
	result.encoding = "utf-8"
	result.__enter__.return_value = result
	result.__exit__.return_value = False
	result.headers = headers or {}
	result.iter_content.return_value = [body]
	return result


class TestRahkaranEncryption(unittest.TestCase):
	def test_encrypts_exact_payload_using_pkcs1_v15_and_uppercase_hex(self):
		private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		modulus, exponent = rsa_parts(private)
		encrypted = encrypt_password("SID-01", "sensitive-password", modulus, exponent)
		self.assertEqual(encrypted, encrypted.upper())
		self.assertEqual(
			private.decrypt(bytes.fromhex(encrypted), padding.PKCS1v15()),
			b"SID-01--sensitive-password",
		)


class TestSessionLogin(unittest.TestCase):
	@patch("frappe_rahkaran.auth.session_login.requests.post")
	@patch("frappe_rahkaran.auth.session_login.requests.get")
	def test_challenge_cookie_is_sent_and_login_cookie_is_dynamic(self, get, post):
		private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		modulus, exponent = rsa_parts(private)
		challenge = Mock(ok=True, status_code=200, text="{}")
		challenge.json.return_value = {"id": "SID", "rsa": {"M": modulus, "E": exponent}}
		challenge.headers = {}
		challenge.raw.headers.getlist.return_value = ["challenge=temporary; Path=/"]
		logged_in = Mock(ok=True, status_code=200, text="{}")
		logged_in.headers = {}
		logged_in.raw.headers.getlist.return_value = ["sg-auth-future=new-cookie; Path=/; Secure"]
		get.return_value, post.return_value = challenge, logged_in
		result = login("https://rahkaran.example", "operator", "plain-secret")
		self.assertEqual(result["cookie"], "sg-auth-future=new-cookie")
		self.assertEqual(get.call_args.args[0], "https://rahkaran.example/Framework/Services/AuthenticationService.svc/Session")
		arguments = post.call_args.kwargs
		self.assertEqual(arguments["headers"]["Cookie"], "challenge=temporary")
		self.assertEqual(arguments["json"]["sessionId"], "SID")
		decrypted = private.decrypt(
			bytes.fromhex(arguments["json"]["password"]), padding.PKCS1v15()
		)
		self.assertEqual(decrypted, b"SID--plain-secret")
		self.assertFalse(arguments["allow_redirects"])

	@patch("frappe_rahkaran.auth.session_login.requests.post")
	@patch("frappe_rahkaran.auth.session_login.requests.get")
	def test_uses_challenge_cookie_when_login_response_has_no_cookie(self, get, post):
		private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		modulus, exponent = rsa_parts(private)
		challenge = Mock(ok=True, status_code=200, text="{}")
		challenge.json.return_value = {"id": "SID", "M": modulus, "E": exponent}
		challenge.headers = {}
		challenge.raw.headers.getlist.return_value = ["session=challenge; Path=/"]
		logged_in = Mock(ok=True, status_code=200, text="{}")
		logged_in.headers = {}
		logged_in.raw.headers.getlist.return_value = []
		get.return_value, post.return_value = challenge, logged_in
		self.assertEqual(
			login("https://rahkaran.example", "operator", "secret")["cookie"],
			"session=challenge",
		)

	@patch("frappe_rahkaran.auth.session_login.requests.post")
	@patch("frappe_rahkaran.auth.session_login.requests.get")
	def test_bad_credentials_are_sanitized(self, get, post):
		private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		modulus, exponent = rsa_parts(private)
		challenge = Mock(ok=True, status_code=200, text="{}")
		challenge.json.return_value = {"id": "SID", "M": modulus, "E": exponent}
		challenge.headers = {}
		challenge.raw.headers.getlist.return_value = []
		rejected = Mock(ok=False, status_code=401, text="password=plain-secret")
		rejected.headers = {}
		rejected.raw.headers.getlist.return_value = []
		get.return_value, post.return_value = challenge, rejected
		with self.assertRaises(AuthenticationError) as error:
			login("https://rahkaran.example", "operator", "plain-secret")
		self.assertNotIn("plain-secret", str(error.exception))

	@patch("frappe_rahkaran.auth.session_login.requests.get", side_effect=requests.Timeout)
	def test_authentication_timeout_is_safe(self, _get):
		with self.assertRaises(ConnectionError) as error:
			login("https://rahkaran.example", "operator", "secret")
		self.assertNotIn("secret", str(error.exception))


class TestRahkaranHttpClient(unittest.TestCase):
	def setUp(self):
		self.settings = Mock(
			base_url="https://rahkaran.example", report_timeout_seconds=30
		)
		self.settings.db_set = Mock()
		self.get_single = patch("frappe.get_single", return_value=self.settings)
		self.get_single.start()
		self.addCleanup(self.get_single.stop)
		self.manager = types.ModuleType("frappe_rahkaran.auth.session_manager")
		self.manager.get_session = Mock(
			side_effect=[{"cookie": "old=1"}, {"cookie": "fresh=2"}]
		)
		self.manager.invalidate = Mock()
		self.modules = patch.dict(sys.modules, {self.manager.__name__: self.manager})
		self.modules.start()
		self.addCleanup(self.modules.stop)

	@patch("frappe_rahkaran.client.http_client.requests.request")
	def test_401_reauthenticates_once_and_retries_with_new_cookie(self, send):
		send.side_effect = [response(401), response(200, b"[]")]
		self.assertEqual(request_json("POST", REPORTING_PATH, {"reportPath": "/DataSources/r"}), [])
		self.assertEqual(send.call_count, 2)
		self.assertEqual(send.call_args_list[0].kwargs["headers"]["Cookie"], "old=1")
		self.assertEqual(send.call_args_list[1].kwargs["headers"]["Cookie"], "fresh=2")
		self.assertTrue(
			all(call.kwargs["allow_redirects"] is False for call in send.call_args_list)
		)
		self.manager.invalidate.assert_called_once_with()

	@patch("frappe_rahkaran.client.http_client.requests.request")
	def test_repeated_403_fails_after_one_reauthentication(self, send):
		send.side_effect = [response(403), response(403)]
		with self.assertRaises(AuthenticationError):
			request_json("POST", REPORTING_PATH, {"reportPath": "/DataSources/r"})
		self.assertEqual(send.call_count, 2)

	@patch("frappe_rahkaran.client.http_client.requests.request", side_effect=requests.Timeout)
	def test_transient_timeout_retries_only_twice(self, send):
		with self.assertRaises(ConnectionError):
			request_json("POST", REPORTING_PATH, {"reportPath": "/DataSources/r"})
		self.assertEqual(send.call_count, 2)

	@patch("frappe_rahkaran.client.http_client.requests.request")
	def test_response_body_limit_is_enforced(self, send):
		send.return_value = response(200, b"a" * 11)
		with self.assertRaises(ResponseError):
			request_json("POST", REPORTING_PATH, {}, max_bytes=10)

	@patch("frappe_rahkaran.reporting.report_client.request_json")
	def test_reporting_adapter_uses_generic_schema_and_preserves_string_ids(self, send):
		self.settings.max_rows = 5
		send.return_value = [
			{
				"Title": "Live title",
				"Headers": {"A": "ID", "B": "Name"},
				"Rows": [{"A": "0012", "B": "Employee"}],
			}
		]
		sections = read_report("/DataSources/example")
		self.assertEqual(sections[0]["rows"][0]["A"], "0012")
		self.assertEqual(sections[0]["title"], "Live title")

	@patch("frappe_rahkaran.reporting.report_client.request_json")
	def test_reporting_adapter_rejects_non_finite_numbers_and_unknown_columns(self, send):
		self.settings.max_rows = 5
		send.return_value = [
			{"Title": "T", "Headers": {"A": "A"}, "Rows": [{"A": float("nan")}]}
		]
		with self.assertRaises(ResponseError):
			read_report("/DataSources/example")
		send.return_value = [
			{"Title": "T", "Headers": {"A": "A"}, "Rows": [{"B": "outside header"}]}
		]
		with self.assertRaises(ResponseError):
			read_report("/DataSources/example")


if __name__ == "__main__":
	unittest.main()
