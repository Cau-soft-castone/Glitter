"""aup_labels.py — Audacity ProjectSerializer 블롭을 작은 인코더로 만들어 라벨 추출을 확인한다."""
import sqlite3
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'eval'))
import aup_labels as al  # noqa: E402


class _Encoder:
    """테스트용 최소 인코더 (4.0.2 파일에서 확인한 토큰 폭과 같게)."""

    def __init__(self):
        self.names = {}
        self.dict = bytearray([al.FT_CHARSIZE, 4])
        self.doc = bytearray()

    def name(self, s):
        if s not in self.names:
            self.names[s] = len(self.names)
            raw = s.encode('utf-32-le')
            self.dict += struct.pack('<Bhh', al.FT_NAME, self.names[s], len(raw)) + raw
        return self.names[s]

    def start(self, tag):
        self.doc += struct.pack('<Bh', al.FT_STARTTAG, self.name(tag))

    def end(self, tag):
        self.doc += struct.pack('<Bh', al.FT_ENDTAG, self.name(tag))

    def string(self, key, value):
        raw = value.encode('utf-32-le')
        self.doc += struct.pack('<Bhi', al.FT_STRING, self.name(key), len(raw)) + raw

    def double(self, key, value):
        self.doc += struct.pack('<Bhdi', al.FT_DOUBLE, self.name(key), value, -1)

    def integer(self, key, value):
        self.doc += struct.pack('<Bhi', al.FT_INT, self.name(key), value)

    def binary(self, key, blob):
        self.doc += struct.pack('<Bhi', al.FT_BINARY, self.name(key), len(blob)) + blob

    def raw(self, text):
        raw = text.encode('utf-32-le')
        self.doc += struct.pack('<Bi', al.FT_RAW, len(raw)) + raw


def _project_blobs(labels):
    e = _Encoder()
    e.raw('<?xml version="1.0"?>')
    e.start('project')
    e.string('audacityversion', '4.0.2')
    e.start('thumbnail')
    e.binary('data', b'\x89PNG' + bytes(range(256)))
    e.end('thumbnail')
    e.start('labeltrack')
    e.string('name', '레이블 1')
    e.integer('numlabels', len(labels))
    for t, t1, title in labels:
        e.start('label')
        e.double('t', t)
        e.double('t1', t1)
        e.string('title', title)
        e.end('label')
    e.end('labeltrack')
    e.end('project')
    return bytes(e.dict), bytes(e.doc)


LABELS = [(19.36, 27.2, 'B'), (5.34, 6.37, 'A'), (72.61, 74.3, '/laugh'), (6.96, 6.96, 'C'), (1.0, 2.0, 'say "hi"')]


class AupLabelsTest(unittest.TestCase):
    def test_decode_and_extract_sorted(self):
        rows = al.labels_from_xml(al.decode(*_project_blobs(LABELS)))
        self.assertEqual([(1.0, 2.0, 'say "hi"'), (5.34, 6.37, 'A'), (6.96, 6.96, 'C'), (19.36, 27.2, 'B'), (72.61, 74.3, '/laugh')], rows)

    def test_read_project_from_sqlite_and_write_txt(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'take.aup4'
            con = sqlite3.connect(str(path))
            con.execute('CREATE TABLE project(id INTEGER PRIMARY KEY, dict BLOB, doc BLOB)')
            con.execute('INSERT INTO project VALUES (1, ?, ?)', _project_blobs(LABELS))
            con.commit()
            con.close()
            rows = al.labels_from_xml(al.decode(*al.read_project(path)))
            out = Path(tmp) / 'take.txt'
            al.write_labels(rows, out)
            lines = out.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(LABELS), len(lines))
            self.assertEqual('5.340000\t6.370000\tA', lines[1])
            self.assertTrue(lines[0].endswith('\tsay "hi"'))

    def test_unknown_token_raises(self):
        d, doc = _project_blobs(LABELS[:1])
        with self.assertRaises(ValueError):
            al.decode(d, doc + bytes([99]))


if __name__ == '__main__':
    unittest.main()
