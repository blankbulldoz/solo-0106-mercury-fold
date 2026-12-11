class Reject(Exception):
    def __init__(self, status, code, **details):
        super().__init__(code)
        self.status = status
        self.body = dict(code=code, **details)


class ClientGone(Exception):
    """The caller closed the connection while a long read was still waiting."""
