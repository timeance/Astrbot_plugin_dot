class DotError(Exception):
    code = "dot_error"


class ReauthRequiredError(DotError):
    code = "reauth_required"


class TemporarilyUnavailableError(DotError):
    code = "temporarily_unavailable"


class RequestExpiredError(DotError):
    code = "request_expired"


class OutcomeUnknownError(DotError):
    code = "outcome_unknown"


class WorkspaceSuspendedError(DotError):
    code = "workspace_suspended"


class AccountDriftError(DotError):
    code = "account_drift"


class AccessChallengeError(DotError):
    code = "access_challenge"


class ProtocolError(DotError):
    code = "protocol_error"


ERRORS = {cls.code: cls for cls in DotError.__subclasses__()}
