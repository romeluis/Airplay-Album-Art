import logging

from airplay_art.main import _PortCheckFilter


def record(exc):
    return logging.LogRecord("websockets.server", 40, "", 0, "opening handshake failed", (),
                             (type(exc), exc, None))


def test_port_checks_are_not_logged_but_real_errors_are():
    port_check = ValueError("did not receive a valid HTTP request")
    port_check.__cause__ = EOFError("connection closed")
    assert not _PortCheckFilter().filter(record(port_check))
    assert _PortCheckFilter().filter(record(ValueError("bad header")))
