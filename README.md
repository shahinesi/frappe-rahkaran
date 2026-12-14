# Frappe Rahkaran

`frappe_rahkaran` is an installable Frappe app that connects to Rahkaran ERP through its SessionLogin and Reporting APIs. It manages a short-lived authenticated session, validates report responses, and provides an integration boundary for synchronizing Rahkaran data into standard ERPNext and HRMS DocTypes.

## Architecture

```text
Rahkaran Settings → SessionLogin → Shared API Client → Reporting Adapter → ERPNext / HRMS Sync
```

The connector does not connect directly to Rahkaran's database. It uses HTTPS with certificate validation enabled and does not require ODBC or a SQL Server driver. Employee, User, Department, Designation and Issue remain standard Frappe/ERPNext/HRMS DocTypes; the app does not introduce a duplicate ticket DocType.

## Install

Install the app into a Bench that already has compatible Frappe, ERPNext and HRMS versions, then install it on the intended site:

```shell
bench get-app https://github.com/shahinesi/frappe-rahkaran
bench --site <site-name> install-app frappe_rahkaran
bench --site <site-name> migrate
```

The app metadata targets Frappe/ERPNext/HRMS v17 and Python 3.14. Confirm compatibility with the actual Bench before installing.

## Configure the connection

Open **Rahkaran Settings** as a System Manager. Set the HTTPS Base URL, username and password, save, then use **Test Login** and **Connect**. The Password field uses Frappe's password storage. Session cookies are kept in the per-site cache and are not returned to the browser or written to logs.

The default Base URL is an environment-specific example. Replace it with the Rahkaran instance URL for the installation. Credentials must not be committed to source control.

## Authentication and reports

Authentication uses the Rahkaran SessionLogin challenge, RSA PKCS#1 v1.5 password encryption, and the cookie returned by Login. The session manager renews sessions before the configured expiry and retries an unauthorized report request once after authenticating again.

Reports use `ExportReportToJson`. Default report paths are marked **unverified** and can be changed in Settings. Report section titles and column names are not assumed: use **Test Employee Report** and **Test Organization Report** to inspect live metadata before configuring mappings. A successful test against a live Rahkaran server is required before describing a report schema as verified.

## Synchronization

Employee and organization mappings are JSON settings keyed by ERPNext target field and exact source header. The synchronization service supports manual execution, dry run and a configurable Frappe scheduled job. Full-snapshot verification and an approved row count are required before bulk deactivation can be enabled. Inspect the live report and run a dry run before the first write.

## API

Whitelisted operations are defined in `frappe_rahkaran.api`; all mutating and connection operations require the System Manager role and POST. Available operations include `status`, `test_login`, `connect`, `disconnect`, `test_connection`, `test_report`, `sync` and `retry_failed_sync`. Passwords and session cookies are never included in API responses.

## Security

- HTTPS is required; TLS verification is not disabled.
- Authentication and reporting calls have bounded timeouts and response size limits.
- Report retries are bounded, and the client only retries the read-style reporting operation.
- Credentials are stored in the Frappe Password field; session cookies are ephemeral cache data.
- Errors and responses are sanitized to avoid exposing credentials or cookies.
- Configure only trusted Rahkaran Base URLs and least-privilege Rahkaran credentials.

## Tests and documentation

Run the app tests with `bench --site <site-name> run-tests --app frappe_rahkaran`. Unit tests do not establish that a live Rahkaran endpoint, report schema, SMTP delivery, or user login works.

See `docs/architecture.md`, `docs/api.md`, `docs/setup.md`, `docs/sync.md`, `docs/testing.md` and `docs/upgrade-rollback.md` for details. Report paths, report titles and source column names remain unverified until confirmed against live responses.
