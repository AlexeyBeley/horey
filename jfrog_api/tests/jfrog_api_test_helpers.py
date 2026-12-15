"""
Offline test helpers: synthetic OpenPGP keys, in-memory image layers and a fake Docker registry.

"""

import base64
import gzip
import io
import json
import tarfile
from unittest.mock import MagicMock

DAY = 24 * 3600
KEY_CREATED = 1_600_000_000


def packet(tag, body):
    """
    New format OpenPGP packet.
    """

    if len(body) < 192:
        length = bytes([len(body)])
    else:
        length = b"\xff" + len(body).to_bytes(4, "big")
    return bytes([0xC0 | tag]) + length + body


def subpacket(subpacket_type, data):
    return bytes([len(data) + 1, subpacket_type]) + data


def public_key_body(created, material):
    return b"\x04" + created.to_bytes(4, "big") + bytes([22]) + material


def signature(sig_type, created, key_expiration_seconds=None, issuer=None):
    hashed = subpacket(2, created.to_bytes(4, "big"))
    if key_expiration_seconds is not None:
        hashed += subpacket(9, key_expiration_seconds.to_bytes(4, "big"))
    unhashed = subpacket(16, bytes.fromhex(issuer)) if issuer else b""
    body = (b"\x04" + bytes([sig_type, 22, 8]) + len(hashed).to_bytes(2, "big") + hashed
            + len(unhashed).to_bytes(2, "big") + unhashed + b"\x00\x00")
    return packet(2, body)


def build_key(primary_expiration_days, subkey_expiration_days, renewed_primary_expiration_days=None,
              material=b"material-horey"):
    """
    Primary key + user id + self signature(s) + subkey + binding signature.

    @return: (binary key, primary key id, subkey key id)
    """

    import hashlib  # pylint: disable=import-outside-toplevel

    primary_body = public_key_body(KEY_CREATED, material)
    subkey_body = public_key_body(KEY_CREATED, material + b"-sub")
    primary_id = hashlib.sha1(b"\x99" + len(primary_body).to_bytes(2, "big") + primary_body).hexdigest().upper()[-16:]
    subkey_id = hashlib.sha1(b"\x99" + len(subkey_body).to_bytes(2, "big") + subkey_body).hexdigest().upper()[-16:]

    data = packet(6, primary_body) + packet(13, b"User Horey <user-horey@horey.com>")
    data += signature(0x13, KEY_CREATED, primary_expiration_days * DAY, issuer=primary_id)
    if renewed_primary_expiration_days is not None:
        data += signature(0x13, KEY_CREATED + 10 * DAY, renewed_primary_expiration_days * DAY, issuer=primary_id)
    data += packet(14, subkey_body)
    data += signature(0x18, KEY_CREATED, subkey_expiration_days * DAY, issuer=primary_id)
    return data, primary_id, subkey_id


def armor(data):
    encoded = base64.b64encode(data).decode()
    lines = [encoded[index:index + 64] for index in range(0, len(encoded), 64)]
    return ("-----BEGIN PGP PUBLIC KEY BLOCK-----\nComment: horey\n\n" + "\n".join(lines)
            + "\n=abcd\n-----END PGP PUBLIC KEY BLOCK-----\n")


def layer(files):
    """
    gzip tar layer. files: {path: bytes | ("symlink", target)}
    """

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path, content in files.items():
            info = tarfile.TarInfo(path.lstrip("/"))
            if isinstance(content, tuple):
                info.type = tarfile.SYMTYPE
                info.linkname = content[1]
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    return gzip.compress(buffer.getvalue())


class RawStream(io.BytesIO):
    """
    urllib3 raw stream stand-in.
    """

    decode_content = False

    def read(self, size=-1, decode_content=None):  # pylint: disable=arguments-differ
        return super().read(size)


def response(json_data=None, content=b"", headers=None, status_code=200, text="", links=None):
    ret = MagicMock()
    ret.status_code = status_code
    ret.json.return_value = json_data
    ret.content = content if content else json.dumps(json_data).encode() if json_data is not None else b""
    ret.raw = RawStream(ret.content)
    ret.headers = headers or {}
    ret.text = text
    ret.links = links or {}
    return ret


class FakeRegistry:
    """
    Answers session.get by url suffix.
    """

    def __init__(self):
        self.routes = {}
        self.calls = []

    def add(self, url_suffix, resp):
        self.routes[url_suffix] = resp

    def get(self, url, params=None, headers=None, stream=False, timeout=None):  # pylint: disable=unused-argument
        self.calls.append({"url": url, "params": params, "headers": headers})
        for url_suffix, resp in self.routes.items():
            if url.endswith(url_suffix):
                if isinstance(resp, list):
                    return resp.pop(0)
                if hasattr(resp.raw, "seek"):
                    resp.raw.seek(0)
                return resp
        return response(status_code=404, text=f"not found {url}")
