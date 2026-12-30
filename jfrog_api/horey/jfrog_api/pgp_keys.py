"""
Minimal OpenPGP public key parser: key ids, fingerprints, creation and expiration times.
Replaces "gpg --show-keys" where gpg is not installed. Signatures are not verified.

Reads ASCII armored blocks (also the inline "Signed-By:" blocks of deb822 apt sources)
and binary keyrings (apt *.gpg files).

"""

import base64
import datetime
import hashlib
import re

ARMOR_BLOCK_RE = re.compile(
    r"-----BEGIN PGP PUBLIC KEY BLOCK-----(.*?)-----END PGP PUBLIC KEY BLOCK-----", re.DOTALL
)

PUBLIC_KEY_TAG = 6
PUBLIC_SUBKEY_TAG = 14
USER_ID_TAG = 13
SIGNATURE_TAG = 2

PRIMARY_SELF_SIGNATURE_TYPES = {0x10, 0x11, 0x12, 0x13, 0x1F}
SUBKEY_BINDING_SIGNATURE_TYPE = 0x18
KEY_REVOCATION_SIGNATURE_TYPE = 0x20
SUBKEY_REVOCATION_SIGNATURE_TYPE = 0x28

SUBPACKET_SIGNATURE_CREATION_TIME = 2
SUBPACKET_KEY_EXPIRATION_TIME = 9
SUBPACKET_ISSUER = 16
SUBPACKET_KEY_FLAGS = 27
SUBPACKET_ISSUER_FINGERPRINT = 33

ALGORITHMS = {1: "RSA", 2: "RSA-E", 3: "RSA-S", 16: "Elgamal", 17: "DSA", 18: "ECDH", 19: "ECDSA",
              22: "EdDSA", 25: "X25519", 26: "X448", 27: "Ed25519", 28: "Ed448"}


def looks_like_pgp_key(data: bytes) -> bool:
    """
    Armored public key block, or a binary packet stream starting with a public key packet.

    @param data:
    @return:
    """

    if b"-----BEGIN PGP PUBLIC KEY BLOCK-----" in data:
        return True
    if not data or not data[0] & 0x80:
        return False
    tag = data[0] & 0x3F if data[0] & 0x40 else (data[0] >> 2) & 0x0F
    return tag == PUBLIC_KEY_TAG


def dearmor(text: str) -> list[bytes]:
    """
    Binary packets of every armored public key block in the text.
    Handles deb822 field folding: leading whitespace is stripped and a "." line is an empty line.

    @param text:
    @return:
    """

    ret = []
    for match in ARMOR_BLOCK_RE.finditer(text):
        body = []
        for line in match.group(1).splitlines():
            line = line.strip()
            if not line or line == "." or ":" in line:
                continue  # empty lines and armor headers ("Version: ..."), base64 has no ":"
            if line.startswith("=") and len(line) == 5:
                break  # CRC24 checksum
            body.append(line)
        ret.append(base64.b64decode("".join(body)))
    return ret


def iter_packets(data: bytes):
    """
    Yield (tag, body) of the OpenPGP packets.

    @param data:
    @return:
    """

    index = 0
    while index < len(data):
        ctb = data[index]
        index += 1
        if not ctb & 0x80:
            raise ValueError(f"Not an OpenPGP packet at offset {index - 1}")

        if ctb & 0x40:
            tag = ctb & 0x3F
            body = b""
            while True:
                first = data[index]
                index += 1
                partial = False
                if first < 192:
                    length = first
                elif first < 224:
                    length = ((first - 192) << 8) + data[index] + 192
                    index += 1
                elif first == 255:
                    length = int.from_bytes(data[index:index + 4], "big")
                    index += 4
                else:
                    length = 1 << (first & 0x1F)
                    partial = True
                body += data[index:index + length]
                index += length
                if not partial:
                    break
        else:
            tag = (ctb >> 2) & 0x0F
            length_type = ctb & 0x03
            if length_type == 3:
                length = len(data) - index
            else:
                length_size = 1 << length_type
                length = int.from_bytes(data[index:index + length_size], "big")
                index += length_size
            body = data[index:index + length]
            index += length

        yield tag, body


def _iter_subpackets(data: bytes):
    index = 0
    while index < len(data):
        first = data[index]
        index += 1
        if first < 192:
            length = first
        elif first < 255:
            length = ((first - 192) << 8) + data[index] + 192
            index += 1
        else:
            length = int.from_bytes(data[index:index + 4], "big")
            index += 4
        if length == 0:
            continue
        yield data[index] & 0x7F, data[index + 1:index + length]
        index += length


def parse_signature(body: bytes) -> dict:
    """
    Signature type, creation time, key expiration (seconds after the key creation, 0 - never), issuer.

    @param body:
    @return:
    """

    version = body[0]
    ret = {"version": version, "type": None, "created": None, "key_expiration_seconds": None,
           "issuer_key_id": None, "issuer_fingerprint": None, "key_flags": None}
    if version == 3:
        ret["type"] = body[2]
        ret["created"] = int.from_bytes(body[3:7], "big")
        ret["issuer_key_id"] = body[7:15].hex().upper()
        return ret
    if version not in (4, 5, 6):
        return ret

    ret["type"] = body[1]
    count_size = 4 if version == 6 else 2
    index = 4
    hashed_length = int.from_bytes(body[index:index + count_size], "big")
    index += count_size
    hashed = body[index:index + hashed_length]
    index += hashed_length
    unhashed_length = int.from_bytes(body[index:index + count_size], "big")
    index += count_size
    unhashed = body[index:index + unhashed_length]

    for hashed_area, area in ((True, hashed), (False, unhashed)):
        for subpacket_type, data in _iter_subpackets(area):
            if subpacket_type == SUBPACKET_SIGNATURE_CREATION_TIME and hashed_area:
                ret["created"] = int.from_bytes(data, "big")
            elif subpacket_type == SUBPACKET_KEY_EXPIRATION_TIME and hashed_area:
                ret["key_expiration_seconds"] = int.from_bytes(data, "big")
            elif subpacket_type == SUBPACKET_KEY_FLAGS and hashed_area:
                ret["key_flags"] = data[0] if data else 0
            elif subpacket_type == SUBPACKET_ISSUER:
                ret["issuer_key_id"] = data.hex().upper()
            elif subpacket_type == SUBPACKET_ISSUER_FINGERPRINT:
                ret["issuer_fingerprint"] = data[1:].hex().upper()
    return ret


def parse_public_key(body: bytes) -> dict:
    """
    Key version, creation time, algorithm, fingerprint and key id.

    @param body:
    @return:
    """

    version = body[0]
    created = int.from_bytes(body[1:5], "big")
    fingerprint = key_id = None
    if version == 4:
        algorithm = body[5]
        fingerprint = hashlib.sha1(b"\x99" + len(body).to_bytes(2, "big") + body).hexdigest().upper()
        key_id = fingerprint[-16:]
    elif version in (5, 6):
        algorithm = body[5]
        prefix = b"\x9a" if version == 5 else b"\x9b"
        fingerprint = hashlib.sha256(prefix + len(body).to_bytes(4, "big") + body).hexdigest().upper()
        key_id = fingerprint[:16]
    elif version in (2, 3):
        algorithm = body[7]
    else:
        algorithm = None
    return {"version": version, "created": created, "algorithm": ALGORITHMS.get(algorithm, algorithm),
            "fingerprint": fingerprint, "key_id": key_id}


def _timestamp_to_iso(timestamp):
    if timestamp is None:
        return None
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).isoformat()


def _finalize_key(key: dict, now: float) -> dict:
    expiration_seconds = key.pop("_expiration_seconds", None)
    key.pop("_self_signature_created", None)
    expires = key["created"] + expiration_seconds if expiration_seconds else None
    key["expires"] = _timestamp_to_iso(expires)
    key["expired"] = expires is not None and expires <= now
    key["created"] = _timestamp_to_iso(key["created"])
    return key


def _is_self_signature(signature: dict, key: dict) -> bool:
    if signature["issuer_fingerprint"] and key["fingerprint"]:
        return signature["issuer_fingerprint"] == key["fingerprint"]
    if signature["issuer_key_id"] and key["key_id"]:
        return signature["issuer_key_id"] == key["key_id"]
    return True


def _apply_signature(key: dict, primary: dict, signature: dict, expiration_types: set[int],
                     revocation_type: int) -> None:
    if not _is_self_signature(signature, primary):
        return
    if signature["type"] == revocation_type:
        key["revoked"] = True
        return
    if signature["type"] not in expiration_types:
        return
    created = signature["created"] or 0
    if created >= key.get("_self_signature_created", -1):
        key["_self_signature_created"] = created
        key["_expiration_seconds"] = signature["key_expiration_seconds"]
        if signature["key_flags"] is not None:
            key["usage"] = _usage(signature["key_flags"])


def _usage(flags: int) -> str:
    return "".join(letter for bit, letter in ((0x01, "C"), (0x02, "S"), (0x0C, "E"), (0x20, "A")) if flags & bit)


def parse_keys(data: bytes, now: float | None = None) -> list[dict]:
    """
    Parse public keys from armored text or a binary keyring.

    Each key: key_id (16 hex), fingerprint, algorithm, created, expires (None - never), expired, revoked,
    usage, user_ids and subkeys (the same fields). apt EXPKEYSIG <key id> names a primary key or a subkey.

    @param data:
    @param now: epoch seconds the expiration is checked against. Default: the current time.
    @return:
    """

    now = datetime.datetime.now(datetime.timezone.utc).timestamp() if now is None else now
    if b"-----BEGIN PGP PUBLIC KEY BLOCK-----" in data:
        chunks = dearmor(data.decode("utf-8", errors="replace"))
    else:
        chunks = [data]

    keys = []
    for chunk in chunks:
        primary = None
        current = None
        for tag, body in iter_packets(chunk):
            if tag == PUBLIC_KEY_TAG:
                primary = parse_public_key(body)
                primary.update({"revoked": False, "usage": None, "user_ids": [], "subkeys": []})
                keys.append(primary)
                current = primary
            elif primary is None:
                continue
            elif tag == USER_ID_TAG:
                primary["user_ids"].append(body.decode("utf-8", errors="replace"))
                current = primary
            elif tag == PUBLIC_SUBKEY_TAG:
                current = parse_public_key(body)
                current.update({"revoked": False, "usage": None})
                primary["subkeys"].append(current)
            elif tag == SIGNATURE_TAG:
                signature = parse_signature(body)
                if current is primary:
                    _apply_signature(primary, primary, signature, PRIMARY_SELF_SIGNATURE_TYPES,
                                     KEY_REVOCATION_SIGNATURE_TYPE)
                else:
                    _apply_signature(current, primary, signature, {SUBKEY_BINDING_SIGNATURE_TYPE},
                                     SUBKEY_REVOCATION_SIGNATURE_TYPE)

    for key in keys:
        for subkey in key["subkeys"]:
            _finalize_key(subkey, now)
        _finalize_key(key, now)
    return keys


def normalize_key_id(key_id: str) -> str:
    """
    "0x04419af5db496db2" -> "04419AF5DB496DB2". Fingerprints may contain spaces.

    @param key_id:
    @return:
    """

    key_id = key_id.strip().replace(" ", "").upper()
    return key_id[2:] if key_id.startswith("0X") else key_id


def find_key(keys: list[dict], key_id: str) -> dict | None:
    """
    The primary key or subkey whose key id / fingerprint ends with key_id (short, long id or fingerprint).

    @param keys: parse_keys result
    @param key_id:
    @return: {"primary_key_id", "is_subkey", "key"} or None
    """

    key_id = normalize_key_id(key_id)
    for key in keys:
        for candidate, is_subkey in [(key, False)] + [(subkey, True) for subkey in key["subkeys"]]:
            for value in (candidate.get("fingerprint"), candidate.get("key_id")):
                if value and value.endswith(key_id):
                    return {"primary_key_id": key["key_id"], "is_subkey": is_subkey, "key": candidate}
    return None
