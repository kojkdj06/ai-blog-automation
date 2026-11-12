"""Frozen dataset checksum contract; normalize CRLF only, without parsing JSON."""
import hashlib


SYNTHETIC_POLICY_LF_SHA256 = '1cfa7fd1ec2fce276bd640808e3a532ca38d53865de7b4c1ae15e1bfdef899c8'


def normalized_dataset_sha256(raw):
    return hashlib.sha256(raw.replace(b'\r\n', b'\n')).hexdigest()
