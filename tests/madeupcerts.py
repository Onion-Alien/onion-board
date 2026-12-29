"""Certificates made up while a test runs: a root nobody trusts, and a site's certificate
signed by it. Plain Python, so no key is kept in the repo and nothing extra is installed."""
import base64
import hashlib
import secrets
import time

_SMALL = [n for n in range(3, 2000, 2) if all(n % d for d in range(3, int(n ** .5) + 1, 2))]


def _prime(bits: int) -> int:
    while True:
        n = secrets.randbits(bits) | 3 << (bits - 2) | 1
        if all(n % p for p in _SMALL) and all(pow(a, n - 1, n) == 1 for a in (2, 3, 5)):
            return n


class Key:
    def __init__(self):
        self.e = 65537
        while True:
            self.p, self.q = _prime(1024), _prime(1024)
            phi = (self.p - 1) * (self.q - 1)
            if self.p != self.q and phi % self.e:
                break
        self.n, self.d = self.p * self.q, pow(self.e, -1, phi)
        self.public = _seq(_int(self.n), _int(self.e))

    def sign(self, data: bytes) -> bytes:
        info = _seq(_seq(_oid("2.16.840.1.101.3.4.2.1"), b"\x05\x00"),
                    _tlv(4, hashlib.sha256(data).digest()))
        block = b"\x00\x01" + b"\xff" * (253 - len(info)) + b"\x00" + info
        return pow(int.from_bytes(block, "big"), self.d, self.n).to_bytes(256, "big")

    def pem(self) -> str:
        p, q, d = self.p, self.q, self.d
        return _pem("RSA PRIVATE KEY", _seq(*map(_int, (
            0, self.n, self.e, d, p, q, d % (p - 1), d % (q - 1), pow(q, -1, p)))))


def _tlv(tag: int, body: bytes) -> bytes:
    size = len(body)
    if size < 128:
        return bytes((tag, size)) + body
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes((tag, 128 | len(length))) + length + body


def _seq(*parts: bytes) -> bytes:
    return _tlv(0x30, b"".join(parts))


def _int(n: int) -> bytes:
    return _tlv(2, n.to_bytes(n.bit_length() // 8 + 1, "big"))


def _oid(text: str) -> bytes:
    a, b, *rest = map(int, text.split("."))
    out = bytearray([a * 40 + b])
    for n in rest:
        part = [n & 127]
        while n := n >> 7:
            part.append(n & 127 | 128)
        out += bytes(reversed(part))
    return _tlv(6, bytes(out))


def _name(text: str) -> bytes:
    return _seq(_tlv(0x31, _seq(_oid("2.5.4.3"), _tlv(12, text.encode()))))


def _when(at: float) -> bytes:
    return _tlv(0x17, time.strftime("%y%m%d%H%M%SZ", time.gmtime(at)).encode())


def _pem(kind: str, der: bytes) -> str:
    return f"-----BEGIN {kind}-----\n{base64.encodebytes(der).decode()}-----END {kind}-----\n"


def certificate(name: str, key: Key, issuer: str, signer: Key, host: str = "",
                days: float = 30) -> str:
    """`name`'s certificate (PEM) signed by `issuer`: a site's for `host`, or a root's
    without one. Good from 60 days ago for 60 + `days` days."""
    def ext(oid: str, value: bytes, critical: bool = False) -> bytes:
        return _seq(_oid(oid), b"\x01\x01\xff" if critical else b"", _tlv(4, value))

    def key_id(k: Key) -> bytes:
        return hashlib.sha1(k.public, usedforsecurity=False).digest()
    exts = [ext("2.5.29.14", _tlv(4, key_id(key))),
            ext("2.5.29.35", _seq(_tlv(0x80, key_id(signer))))]
    if host:
        exts += [ext("2.5.29.19", _seq(), True),
                 ext("2.5.29.17", _seq(_tlv(0x82, host.encode())))]
    else:
        exts += [ext("2.5.29.19", _seq(b"\x01\x01\xff"), True),
                 ext("2.5.29.15", b"\x03\x02\x01\x06", True)]   # signs certificates
    how = _seq(_oid("1.2.840.113549.1.1.11"), b"\x05\x00")   # SHA-256 with RSA
    now = time.time()
    body = _seq(_tlv(0xa0, _int(2)), _int(secrets.randbits(64)), how, _name(issuer),
                _seq(_when(now - 60 * 86400), _when(now + days * 86400)), _name(name),
                _seq(_seq(_oid("1.2.840.113549.1.1.1"), b"\x05\x00"),
                     _tlv(3, b"\x00" + key.public)),
                _tlv(0xa3, _seq(*exts)))
    return _pem("CERTIFICATE", _seq(body, how, _tlv(3, b"\x00" + signer.sign(body))))
