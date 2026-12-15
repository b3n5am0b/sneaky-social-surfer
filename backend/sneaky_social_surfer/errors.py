"""Platform error taxonomy.

In the CLI POC every module raised ``AuthError`` imported from the *Facebook*
session module, which meant a Reddit rate limit and an Instagram checkpoint and
a genuinely expired cookie all arrived as the same exception type. The fetch
pipeline needs to tell them apart: an expired cookie wants the user's attention,
a 429 wants backoff, and a checkpoint must stop dead without retrying.

Every message that reaches a log line or an API response is produced here or by
the adapters, and none of them may contain a cookie value.
"""


class PlatformError(RuntimeError):
    """Base class for every platform-side failure.

    ``state`` is the value written to ``platform_accounts.status`` and reported
    by ``AccountStatus``.
    """

    state = 'error'


class AuthError(PlatformError):
    """Cookies are missing, malformed, expired or rejected.

    Kept under its original name because the ported platform modules raise it in
    dozens of places; the subclasses below carve out the cases that need
    different handling.
    """

    state = 'expired'


class RateLimited(PlatformError):
    """The platform answered 429 (or an equivalent soft block)."""

    state = 'rate_limited'

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class ChallengeRequired(PlatformError):
    """A CAPTCHA, checkpoint or MFA prompt is in the way.

    Never retried and never worked around: the only fix is the user resolving it
    in a real browser and exporting fresh cookies.
    """

    state = 'challenge'


class NotFound(PlatformError):
    """The target of a source does not exist on the platform.

    A wrong handle is the user's typo, not a session problem, and the two must
    never be confused: reported as an auth failure it marks working cookies
    "expired" and opens the breaker, and reported as a bad handle a 429 gets a
    correct creator deleted. ``state`` is deliberately not an account status --
    this is scoped to one source row.
    """

    state = 'not_found'


class SchemaError(PlatformError):
    """The platform's payload no longer has the shape this code expects.

    Distinct from an auth failure on purpose -- it means *our* code needs
    updating, not the user's cookies.
    """

    state = 'error'


def state_for(exc):
    """Map an exception onto a ``platform_accounts.status`` value."""
    if isinstance(exc, PlatformError):
        return exc.state
    return 'error'


_BY_STATE = {
    'expired': AuthError,
    'rate_limited': RateLimited,
    'challenge': ChallengeRequired,
}


def error_for_state(state, detail):
    """Rebuild an exception from a reported ``AccountStatus``.

    ``check()`` deliberately returns a status instead of raising, but the
    breaker needs to know *which kind* of failure it just saw.
    """
    return _BY_STATE.get(state, PlatformError)(detail)
