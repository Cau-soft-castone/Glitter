#!/usr/bin/env python3
"""
aup_labels.py — Audacity 프로젝트(.aup3/.aup4)에서 라벨 트랙을 꺼내 Audacity 내보내기 형식(.txt)으로 쓴다.

  python scripts/eval/aup_labels.py ~/Desktop/20261106_3p_t1.aup4 --out data/labels/20261106_3p_t1.txt

왜 있나: Audacity 4.0 의 파일 → 레이블 내보내기가 버튼을 눌러도 파일을 쓰지 않는다 (11/16 확인).
라벨러는 Cmd+S 로 프로젝트만 저장하면 되고, 이 스크립트가 start<TAB>end<TAB>name 으로 바꿔 준다.
출력은 eval_session.py --labels 에 바로 줄 수 있다.

형식: 프로젝트 파일은 SQLite 이고 project 테이블의 dict/doc 블롭이 Audacity ProjectSerializer 토큰 열이다
(이름 사전 + 시작/끝 태그 + 속성). 토큰 폭은 4.0.2 로 저장된 파일에서 확인한 값이다
(short id, 바이트 길이, Long/Size 4바이트, LongLong 8바이트, 토큰 16 = 이진 데이터).
"""
import argparse
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
from pathlib import Path

FT_CHARSIZE, FT_STARTTAG, FT_ENDTAG, FT_STRING, FT_INT, FT_BOOL, FT_LONG, FT_LONGLONG, FT_SIZE, \
    FT_FLOAT, FT_DOUBLE, FT_DATA, FT_RAW, FT_PUSH, FT_POP, FT_NAME, FT_BINARY = range(17)
ENCODINGS = {1: 'utf-8', 2: 'utf-16-le', 4: 'utf-32-le'}


def decode(dict_bytes: bytes, doc_bytes: bytes) -> str:
    """dict + doc 블롭 → XML 비슷한 텍스트. 라벨 추출에 필요한 만큼만 충실하다 (태그 닫힘 `>` 는 생략)."""
    names: dict[int, str] = {}
    state = {'charsize': 4}
    out: list[str] = []

    def read(buf: bytes) -> None:
        p = 0
        n = len(buf)

        def take(fmt: str):
            nonlocal p
            value = struct.unpack_from('<' + fmt, buf, p)[0]
            p += struct.calcsize('<' + fmt)
            return value

        def text(nbytes: int) -> str:
            nonlocal p
            raw = buf[p:p + nbytes]
            p += nbytes
            return raw.decode(ENCODINGS[state['charsize']])

        while p < n:
            token = buf[p]
            p += 1
            if token == FT_CHARSIZE:
                state['charsize'] = take('B')
            elif token == FT_NAME:
                ident = take('h')
                names[ident] = text(take('h'))
            elif token == FT_STARTTAG:
                out.append('\n<' + names[take('h')])
            elif token == FT_ENDTAG:
                out.append('</' + names[take('h')] + '>')
            elif token == FT_STRING:
                ident = take('h')
                value = text(take('i')).replace('"', '&quot;')
                out.append(f' {names[ident]}="{value}"')
            elif token in (FT_INT, FT_LONG):
                ident = take('h')
                out.append(f' {names[ident]}="{take("i")}"')
            elif token == FT_BOOL:
                ident = take('h')
                out.append(f' {names[ident]}="{take("?")}"')
            elif token == FT_LONGLONG:
                ident = take('h')
                out.append(f' {names[ident]}="{take("q")}"')
            elif token == FT_SIZE:
                ident = take('h')
                out.append(f' {names[ident]}="{take("I")}"')
            elif token == FT_FLOAT:
                ident = take('h')
                value = take('f')
                take('i')   # digits
                out.append(f' {names[ident]}="{value!r}"')
            elif token == FT_DOUBLE:
                ident = take('h')
                value = take('d')
                take('i')   # digits
                out.append(f' {names[ident]}="{value!r}"')
            elif token in (FT_DATA, FT_RAW):
                out.append(text(take('i')))
            elif token in (FT_PUSH, FT_POP):
                pass
            elif token == FT_BINARY:
                ident = take('h')
                length = take('i')
                p += length
                out.append(f' {names[ident]}="<{length} bytes>"')
            else:
                raise ValueError(f'알 수 없는 토큰 {token} (offset {p - 1})')

    read(dict_bytes)
    read(doc_bytes)
    return ''.join(out)


LABEL_RE = re.compile(r'<label t="([^"]+)" t1="([^"]+)" title="([^"]*)"')


def labels_from_xml(xml: str) -> list[tuple[float, float, str]]:
    rows = [(float(m.group(1)), float(m.group(2)), m.group(3).replace('&quot;', '"')) for m in LABEL_RE.finditer(xml)]
    rows.sort()
    return rows


def read_project(path: Path) -> tuple[bytes, bytes]:
    """project 테이블의 dict/doc. Audacity 가 열고 있어도 되도록 -wal/-shm 까지 임시 폴더로 복사해 읽는다."""
    with tempfile.TemporaryDirectory() as tmp:
        for suffix in ('', '-wal', '-shm'):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copy2(src, Path(tmp) / src.name)
        con = sqlite3.connect(str(Path(tmp) / path.name))
        try:
            row = con.execute('select dict, doc from project order by id desc limit 1').fetchone()
        finally:
            con.close()
    if row is None:
        raise ValueError(f'project 테이블이 비어 있음: {path}')
    return bytes(row[0]), bytes(row[1])


def write_labels(rows, out: Path) -> None:
    with open(out, 'w', encoding='utf-8') as f:
        for t, t1, title in rows:
            f.write(f'{t:.6f}\t{t1:.6f}\t{title}\n')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('project', help='.aup3/.aup4 프로젝트 파일')
    ap.add_argument('--out', default=None, help='라벨 txt 경로 (기본: 프로젝트 이름.txt 를 data/labels/ 에)')
    a = ap.parse_args()
    path = Path(a.project).expanduser()
    out = Path(a.out) if a.out else Path(__file__).resolve().parents[2] / 'data' / 'labels' / (path.stem + '.txt')
    rows = labels_from_xml(decode(*read_project(path)))
    if not rows:
        print('라벨 트랙이 없거나 비어 있습니다.', file=sys.stderr)
        return 1
    write_labels(rows, out)
    zero = sum(1 for t, t1, _ in rows if t1 - t < 1e-6)
    print(f'라벨 {len(rows)}개 ({rows[0][0]:.1f}~{rows[-1][1]:.1f}초) → {out}' + (f' · 길이 0 인 점 라벨 {zero}개' if zero else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
