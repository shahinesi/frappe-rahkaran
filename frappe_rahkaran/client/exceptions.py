class RahkaranError(Exception):
	"""Base error with safe text suitable for Frappe UI and logs."""


class AuthenticationError(RahkaranError):
	pass


class ConnectionError(RahkaranError):
	pass


class ResponseError(RahkaranError):
	pass
