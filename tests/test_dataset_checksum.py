"""Check newline portability without weakening the frozen byte-content contract."""
from pathlib import Path
import unittest

from dataset_test_support import SYNTHETIC_POLICY_LF_SHA256, normalized_dataset_sha256


class DatasetChecksumTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / 'evaluation/datasets/synthetic_policy_v1.json'
        cls.lf = path.read_bytes().replace(b'\r\n', b'\n')

    def test_lf_and_crlf_match_fixed_checksum(self):
        for raw in (self.lf, self.lf.replace(b'\n', b'\r\n')):
            with self.subTest(crlf=b'\r\n' in raw):
                self.assertEqual(normalized_dataset_sha256(raw), SYNTHETIC_POLICY_LF_SHA256)

    def test_content_changes_fail_fixed_checksum_for_both_newlines(self):
        changed = self.lf.replace(b'synthetic-policy-v1.0.0', b'synthetic-policy-v1.0.1', 1)
        self.assertNotEqual(changed, self.lf)
        for raw in (changed, changed.replace(b'\n', b'\r\n')):
            with self.subTest(crlf=b'\r\n' in raw):
                self.assertNotEqual(normalized_dataset_sha256(raw), SYNTHETIC_POLICY_LF_SHA256)

    def test_other_whitespace_and_bom_are_not_normalized(self):
        for raw in (self.lf + b' ', self.lf + b'\n', self.lf.replace(b'\n', b'\r', 1),
                    b'\xef\xbb\xbf' + self.lf):
            with self.subTest(raw_prefix=raw[:4], length=len(raw)):
                self.assertNotEqual(normalized_dataset_sha256(raw), SYNTHETIC_POLICY_LF_SHA256)


if __name__ == '__main__':
    unittest.main()
