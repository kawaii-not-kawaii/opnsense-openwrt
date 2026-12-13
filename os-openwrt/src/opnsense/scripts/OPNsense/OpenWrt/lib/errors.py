"""Error codes the backend reports (SPEC section 4.3).

Messages must never contain passwords or session tokens: build them from
host, port, object, method and status codes only.
"""

UNREACHABLE = "UNREACHABLE"
CERT_CHANGED = "CERT_CHANGED"
HOSTKEY_CHANGED = "HOSTKEY_CHANGED"
AUTH_FAILED = "AUTH_FAILED"
ACL_DENIED = "ACL_DENIED"
ROLLED_BACK = "ROLLED_BACK"
INVALID = "INVALID"
UBUS_ERROR = "UBUS_ERROR"
BUSY = "BUSY"
# Not in SPEC 4.3: a bug in the backend itself (an unexpected exception).
INTERNAL = "INTERNAL"

CODES = (UNREACHABLE, CERT_CHANGED, HOSTKEY_CHANGED, AUTH_FAILED, ACL_DENIED,
         ROLLED_BACK, INVALID, UBUS_ERROR, BUSY, INTERNAL)


class OpenWrtError(Exception):
    """A failure with one of the codes above."""

    def __init__(self, code, message):
        if code not in CODES:
            raise ValueError("unknown error code %r" % (code,))
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self):
        return {"error": self.code, "message": self.message}
