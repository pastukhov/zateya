import pytest
from . import lan


def test_bind_internal_only(monkeypatch):
    assert lan.internal_address(None) == "0.0.0.0"
    ip = "192.168.11.6"
    addresses = ["192.168.11.6"]
    monkeypatch.setattr(lan.socket, "gethostbyname_ex", lambda host: (host, [], addresses))
    with pytest.raises(RuntimeError):
        lan.internal_address(ip)
    addresses.append("172.24.0.5")
    assert lan.internal_address(ip) == "172.24.0.5"
