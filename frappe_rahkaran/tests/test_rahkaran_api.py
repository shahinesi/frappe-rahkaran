from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from frappe.tests.utils import FrappeTestCase

from frappe_rahkaran.api import (
	SYNC_JOB_ID,
	SYNC_JOB_TIMEOUT,
	_plain_error_text,
	_release_abandoned_sync_lock,
	get_sync_job_status,
	sync,
)
from frappe_rahkaran.auth.crypto import encrypt_password
from frappe_rahkaran.auth.session_login import login
from frappe_rahkaran.client import http_client
from frappe_rahkaran.client.exceptions import AuthenticationError, ResponseError
from frappe_rahkaran.reporting import report_client


class TestRahkaranAPI(FrappeTestCase):
	def test_rsa_pkcs1_v15_encrypts_exact_session_password_text(self):
		private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		public_numbers = private_key.public_key().public_numbers()
		modulus = format(public_numbers.n, "X")
		exponent = format(public_numbers.e, "X").zfill(6)

		ciphertext = encrypt_password("session-1", "secret", modulus, exponent)
		plaintext = private_key.decrypt(
			bytes.fromhex(ciphertext), padding.PKCS1v15()
		).decode()

		self.assertEqual(plaintext, "session-1--secret")
		self.assertEqual(ciphertext, ciphertext.upper())

	@patch("frappe_rahkaran.auth.session_login.requests.post")
	@patch("frappe_rahkaran.auth.session_login.requests.get")
	def test_login_uses_challenge_cookie_and_login_cookie(self, get, post):
		private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		public_numbers = private_key.public_key().public_numbers()
		get.return_value = SimpleNamespace(
			status_code=200,
			ok=True,
			text="",
			json=lambda: {
				"id": "session-2",
				"M": format(public_numbers.n, "X"),
				"E": format(public_numbers.e, "X").zfill(6),
			},
			headers={"Set-Cookie": "challenge=abc; Path=/; Secure"},
			cookies={},
			raw=SimpleNamespace(headers=SimpleNamespace(getlist=lambda key: [])),
		)
		post.return_value = SimpleNamespace(
			status_code=200,
			ok=True,
			text="{}",
			headers={"Set-Cookie": "sg-auth-Rahkaran=valid; Path=/; HttpOnly"},
			cookies={},
			raw=SimpleNamespace(headers=SimpleNamespace(getlist=lambda key: [])),
		)

		result = login("https://rahkaran.example", "operator", "secret")

		self.assertEqual(result, {"cookie": "sg-auth-Rahkaran=valid"})
		self.assertEqual(post.call_args.kwargs["headers"]["Cookie"], "challenge=abc")
		payload = post.call_args.kwargs["json"]
		self.assertEqual(payload["sessionId"], "session-2")
		self.assertEqual(payload["username"], "operator")
		decrypted = private_key.decrypt(
			bytes.fromhex(payload["password"]), padding.PKCS1v15()
		).decode()
		self.assertEqual(decrypted, "session-2--secret")

	@patch("frappe_rahkaran.auth.session_login.requests.post")
	@patch("frappe_rahkaran.auth.session_login.requests.get")
	def test_login_falls_back_to_challenge_cookie_when_login_omits_cookie(self, get, post):
		private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		public_numbers = private_key.public_key().public_numbers()
		get.return_value = SimpleNamespace(
			status_code=200,
			ok=True,
			text="",
			json=lambda: {
				"id": "session-3",
				"M": format(public_numbers.n, "X"),
				"E": format(public_numbers.e, "X").zfill(6),
			},
			headers={},
			cookies={},
		raw=SimpleNamespace(
			headers=SimpleNamespace(getlist=lambda key: ["challenge=x; Path=/"])
		),
		)
		post.return_value = SimpleNamespace(
			status_code=200,
			ok=True,
			text="{}",
			headers={},
			cookies={},
			raw=SimpleNamespace(headers=SimpleNamespace(getlist=lambda key: [])),
		)
		self.assertEqual(
			login("https://rahkaran.example", "operator", "secret"),
			{"cookie": "challenge=x"},
		)
		self.assertEqual(post.call_args.kwargs["headers"]["Cookie"], "challenge=x")

	@patch("frappe_rahkaran.auth.session_login.requests.get")
	def test_login_rejects_missing_rsa_fields(self, get):
		get.return_value = SimpleNamespace(
			status_code=200, ok=True, text="{}", json=lambda: {"id": "session"}
		)
		with self.assertRaises(AuthenticationError):
			login("https://rahkaran.example", "operator", "secret")

	@patch("frappe_rahkaran.auth.session_manager.invalidate")
	@patch("frappe_rahkaran.auth.session_manager.get_session")
	@patch("frappe_rahkaran.client.http_client.requests.request")
	@patch("frappe_rahkaran.client.http_client.frappe.get_single")
	def test_reporting_request_reauthenticates_once_after_401(
		self, get_single, request, get_session, invalidate
	):
		settings = SimpleNamespace(base_url="https://rahkaran.example", report_timeout_seconds=30)
		get_single.return_value = settings
		get_session.side_effect = [
			{"cookie": "sg-auth-Rahkaran=old", "expires_at": "later"},
			{"cookie": "sg-auth-Rahkaran=new", "expires_at": "later"},
		]
		unauthorized = Mock(status_code=401, ok=False)
		ok = Mock(status_code=200, ok=True, encoding="utf-8")
		ok.headers = {"Content-Length": "2"}
		ok.iter_content.return_value = [b"{}"]
		unauthorized.__enter__ = Mock(return_value=unauthorized)
		unauthorized.__exit__ = Mock(return_value=False)
		ok.__enter__ = Mock(return_value=ok)
		ok.__exit__ = Mock(return_value=False)
		request.side_effect = [unauthorized, ok]

		with patch("frappe_rahkaran.client.http_client.now_datetime", return_value="now"):
			settings.db_set = Mock()
			result = http_client.request_json(
				"POST", http_client.REPORTING_PATH, {"reportPath": "/DataSources/report"}
			)

		self.assertEqual(result, {})
		self.assertEqual(request.call_count, 2)
		self.assertEqual(get_session.call_args_list[0].kwargs, {"force": False})
		self.assertEqual(get_session.call_args_list[1].kwargs, {"force": True})
		invalidate.assert_called_once_with()

	@patch("frappe_rahkaran.reporting.report_client.request_json")
	@patch("frappe_rahkaran.reporting.report_client.frappe.get_single")
	def test_report_normalizes_headers_and_rejects_oversized_sections(
		self, get_single, request_json
	):
		get_single.return_value = SimpleNamespace(report_timeout_seconds=30, max_rows=3)
		request_json.return_value = [
			{
				"Title": "Employees",
				"Headers": {"nationalId": "National ID"},
				"Rows": [{"nationalId": "001"}],
			}
		]
		self.assertEqual(
			report_client.read_report("/DataSources/report"),
			[
				{
					"title": "Employees",
					"columns": [{"name": "nationalId", "label": "National ID"}],
					"rows": [{"nationalId": "001"}],
				}
			],
		)
		request_json.return_value[0]["Rows"] = [{"nationalId": str(index)} for index in range(4)]
		with self.assertRaises(ResponseError):
			report_client.read_report("/DataSources/report")

	def test_bounded_response_rejects_content_length_and_stream_overflow(self):
		declared = SimpleNamespace(headers={"Content-Length": "5"})
		with self.assertRaises(ResponseError):
			http_client._read_bounded(declared, 4)

		streamed = SimpleNamespace(
			headers={}, encoding="utf-8", iter_content=lambda chunk_size: iter([b"123", b"456"])
		)
		with self.assertRaises(ResponseError):
			http_client._read_bounded(streamed, 5)

	@patch("frappe_rahkaran.reporting.report_client.read_report")
	def test_inspection_returns_only_node_type_distinct_count(self, read_report):
		read_report.return_value = [
			{
				"title": "Organization",
				"columns": [
					{"name": "NodeType", "label": "Node Type"},
					{"name": "EmployeeName", "label": "Employee Name"},
				],
				"rows": [
					{"NodeType": "UNIT", "EmployeeName": "Private Person"},
					{"NodeType": "UNIT", "EmployeeName": "Another Person"},
					{"NodeType": "POST", "EmployeeName": "Private Person"},
					{"NodeType": None, "EmployeeName": "Private Person"},
				],
			}
		]

		result = report_client.inspect_report("/DataSources/organization")

		self.assertEqual(result[0]["node_type_distinct_count"], 2)
		self.assertNotIn("rows", result[0])
		self.assertNotIn("Private Person", repr(result))
		self.assertNotIn("UNIT", repr(result))

	@patch("frappe_rahkaran.reporting.report_client.read_report")
	def test_inspection_bounds_unknown_node_types_without_exposing_values(self, read_report):
		read_report.return_value = [
			{
				"title": "Organization",
				"columns": [{"name": "NodeType", "label": "Node Type"}],
				"rows": [
					{"NodeType": "UNIT"},
					{"NodeType": "POST"},
					{"NodeType": "OCCUPANT"},
					{"NodeType": "EXTRA"},
				],
			}
		]

		result = report_client.inspect_report("/DataSources/organization")

		self.assertEqual(result[0]["node_type_distinct_count"], 4)
		self.assertNotIn("UNIT", repr(result))
		self.assertNotIn("EXTRA", repr(result))

	@patch("frappe_rahkaran.reporting.report_client.read_report")
	def test_inspection_redacts_contact_like_node_types(self, read_report):
		read_report.return_value = [
			{
				"title": "Organization",
				"columns": [{"name": "NodeType", "label": "Node Type"}],
				"rows": [{"NodeType": "secret@example.test"}],
			}
		]

		result = report_client.inspect_report("/DataSources/organization")

		self.assertEqual(result[0]["node_type_distinct_count"], 1)
		self.assertNotIn("secret@example.test", repr(result))

	def test_error_html_is_converted_to_safe_plain_text(self):
		self.assertEqual(
			_plain_error_text("<p><strong>خطا</strong></p><script>leak()</script>"), "خطا"
		)

	@patch("frappe_rahkaran.api.frappe.generate_hash", return_value="safe-lock-token")
	@patch("frappe_rahkaran.api.enqueue")
	@patch("frappe_rahkaran.api._require_manager")
	def test_sync_queues_long_background_job(self, require_manager, enqueue, generate_hash):
		result = sync(dry_run=1)

		self.assertEqual(
			result,
			{"ok": True, "status": "Queued", "job_id": SYNC_JOB_ID, "dry_run": True},
		)
		enqueue.assert_called_once_with(
			ANY,
			queue="long",
			timeout=SYNC_JOB_TIMEOUT,
			job_id=SYNC_JOB_ID,
			deduplicate=True,
			enqueue_after_commit=True,
			dry_run=True,
			lock_token="safe-lock-token",
		)

	@patch("frappe_rahkaran.api._require_manager")
	@patch("frappe_rahkaran.api.get_job")
	def test_sync_status_returns_background_job_result(self, get_job, require_manager):
		job = Mock()
		job.get_status.return_value = "finished"
		job.return_value.return_value = {"ok": True, "records_read": 872}
		get_job.return_value = job

		with patch("frappe_rahkaran.api._release_abandoned_sync_lock", return_value=False):
			result = get_sync_job_status(SYNC_JOB_ID)

		self.assertEqual(
			result,
			{"status": "Finished", "result": {"ok": True, "records_read": 872}},
		)

	@patch("frappe_rahkaran.api.frappe.get_all", return_value=[])
	@patch("frappe_rahkaran.api.frappe.cache")
	def test_abandoned_sync_releases_only_its_lock_token(self, cache):
		job = SimpleNamespace(kwargs={"kwargs": {"lock_token": "job-token"}})
		cache.return_value.eval.return_value = 1

		self.assertTrue(_release_abandoned_sync_lock(job))
		cache.return_value.eval.assert_called_once()
		self.assertEqual(cache.return_value.eval.call_args.args[-1], "job-token")

	@patch("frappe_rahkaran.api.frappe.get_all", return_value=["active-log"])
	@patch("frappe_rahkaran.api.frappe.cache")
	def test_abandoned_sync_does_not_release_while_sync_log_is_running(self, cache):
		job = SimpleNamespace(kwargs={"kwargs": {"lock_token": "job-token"}})

		self.assertFalse(_release_abandoned_sync_lock(job))
		cache.return_value.eval.assert_not_called()

	@patch("frappe_rahkaran.api.enqueue")
	@patch("frappe_rahkaran.api.get_job")
	@patch("frappe_rahkaran.api._require_manager")
	def test_sync_reuses_an_active_job_and_its_mode(self, require_manager, get_job, enqueue):
		job = Mock()
		job.get_status.return_value = "started"
		job.kwargs = {"kwargs": {"dry_run": True}}
		get_job.return_value = job

		result = sync(dry_run=0)

		self.assertEqual(
			result,
			{"ok": True, "status": "Started", "job_id": SYNC_JOB_ID, "dry_run": True},
		)
		enqueue.assert_not_called()

