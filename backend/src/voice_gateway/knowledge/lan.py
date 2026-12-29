"""Only the private Compose interface serves the voice socket in production."""
import socket


def internal_address(lan):
    if not lan:
        return "0.0.0.0"
    addresses = set(socket.gethostbyname_ex(socket.gethostname())[2])
    if lan not in addresses or len(addresses) != 2:
        raise RuntimeError("Unexpected semantic network interfaces")
    return (addresses - {lan}).pop()
