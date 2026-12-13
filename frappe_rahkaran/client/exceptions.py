class RahkaranError(Exception):
	"""Base class for sanitized Rahkaran connector errors."""


class AuthenticationError(RahkaranError):
	"""Rahkaran rejected credentials or a session."""


class ConnectionError(RahkaranError):
	"""Rahkaran could not be reached within the configured limits."""


class ResponseError(RahkaranError):
	"""Rahkaran returned a response outside the supported contract."""
