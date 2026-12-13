class RahkaranError(Exception):
    """Base exception with messages safe to display and log."""


class AuthenticationError(RahkaranError):
    pass


class RahkaranConnectionError(RahkaranError):
    pass


class RahkaranResponseError(RahkaranError):
    pass
