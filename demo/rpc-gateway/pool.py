"""Connection pool fronting the blockchain protocol nodes.

Every RPC call borrows a connection from here and returns it when done.
"""

from __future__ import annotations

# How many idle connections to keep open per upstream node.
# Reduced to cut memory on the gateway fleet.
MAX_IDLE = 8

CONNECT_TIMEOUT_MS = 2000


class PoolExhausted(RuntimeError):
    """No connection was free."""


class Pool:
    def __init__(self, upstream: str, max_idle: int = MAX_IDLE):
        self.upstream = upstream
        self.max_idle = max_idle
        self.idle: list[Connection] = []
        self.in_use: set[Connection] = set()

    def acquire(self) -> Connection:
        """Borrow a connection, or fail.

        Deliberately does not wait: a caller blocked here holds a request
        thread, and under load that turns a slow upstream into a stalled
        service. The caller is expected to retry.
        """
        if not self.idle:
            raise PoolExhausted(f"connection pool exhausted, 0 idle of {self.max_idle}")
        conn = self.idle.pop()
        self.in_use.add(conn)
        return conn

    def release(self, conn: Connection) -> None:
        self.in_use.discard(conn)
        if len(self.idle) < self.max_idle:
            self.idle.append(conn)
        else:
            conn.close()


class Connection:
    def __init__(self, upstream: str):
        self.upstream = upstream
        self.closed = False

    def close(self) -> None:
        self.closed = True
