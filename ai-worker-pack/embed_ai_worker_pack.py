#!/usr/bin/env python3
"""ai-worker-pack/.github/* 를 index.html 안의 내장 사본(gzip+base64)으로 굽는다.

마법사는 ①폰 캐시 → ②raw.githubusercontent.com(main) → ③GitHub Contents API
→ ④이 내장 사본 순서로 팩을 읽습니다. ①②③이 모두 막히는 환경(오프라인,
아직 병합 전인 브랜치 미리보기, 사내망)에서도 설치가 되게 하려는 4순위입니다.

사용법 (저장소 루트에서):
    python3 ai-worker-pack/embed_ai_worker_pack.py

팩 파일을 고친 뒤 이 스크립트를 한 번 돌리고 index.html을 함께 커밋하세요.
"""
import base64
import gzip
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACK_DIR = ROOT / 'ai-worker-pack'
INDEX = ROOT / 'index.html'
FILES = [
    '.github/scripts/free_ai.py',
    '.github/scripts/worker_answer.py',
    '.github/scripts/worker_pr.py',
    '.github/scripts/.gitignore',
    '.github/PULL_REQUEST_TEMPLATE.md',
    '.github/workflows/ai-worker.yml',
    '.github/workflows/claude.yml',
]
START = '/* AIW_PACK_EMBED_START */'
END = '/* AIW_PACK_EMBED_END */'


def main():
    payload = {'v': 1, 'files': []}
    for rel in FILES:
        p = PACK_DIR / rel
        if not p.is_file():
            sys.exit(f'팩 파일이 없습니다: {p}')
        payload['files'].append({'path': rel, 'content': p.read_text(encoding='utf-8')})
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    gz = gzip.compress(raw, 9, mtime=0)
    b64 = base64.b64encode(gz).decode('ascii')

    html = INDEX.read_text(encoding='utf-8')
    block = (START + "\n  const AIW_PACK_EMBED_GZ_B64 = '" + b64 + "';\n  " + END)
    pat = re.compile(re.escape(START) + r'.*?' + re.escape(END), re.S)
    if len(pat.findall(html)) != 1:
        sys.exit('index.html에서 AIW_PACK_EMBED_START/END 마커를 정확히 1쌍 찾지 못했습니다')
    new_html = pat.sub(lambda _: block, html, count=1)
    INDEX.write_text(new_html, encoding='utf-8')
    print(f'팩 {len(FILES)}개 · 원본 {len(raw):,}B → gzip {len(gz):,}B → base64 {len(b64):,}B')
    print(f'index.html: {len(html):,} → {len(new_html):,} chars')


if __name__ == '__main__':
    main()
