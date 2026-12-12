#!/usr/bin/env python3
"""@worker-pr — 무료 AI가 직접 코드를 고쳐 브랜치·PR까지 만드는 워커.

흐름
  1. 이슈 본문/댓글에서 요청을 읽는다.
  2. 저장소 파일 목록(`git ls-files`)과 요청과 관련된 구간(줄 번호 포함 발췌)을 프롬프트로 만든다.
     — 앱 본체가 수천 줄이면 파일 전체를 다시 쓰게 할 때 무료 모델 출력이 잘린다. 부분 치환만 시킨다.
     — 무료 엔드포인트의 413(Too Large)/429를 피하려고 발췌 창은 65줄, 최종 프롬프트는 12,000자
       이하로 유지한다. 그래도 413이면 발췌를 7,000자로 한 단계 더 줄여 1회 재시도한다.
  3. ai-worker.yml과 같은 무료 AI 체인(free_ai.py)으로 아래 JSON 하나를 받는다.
     {"branch_slug": "...", "pr_title": "v1.2.3 🔧 ...", "summary": "...",
      "edits": [{"path": "...", "old_text": "...", "new_text": "..."}]}
  4. edits는 정확 치환(파일 안에서 old_text가 **정확히 한 번** 나올 때만)로 적용한다.
     하나라도 어긋나거나 찾지 못하면 아무 파일도 쓰지 않고 중단하고, 이슈에 사유를 댓글로 남긴다.
  5. 수정된 파일의 문법을 검사한다(HTML <script> 블록·.js → `node --check`, .py → ast.parse,
     .json → json.loads). 실패하면 수정을 되돌리고 커밋/PR 전에 중단한다.
  6. 통과하면 `worker-pr/issue-{번호}-{timestamp}` 브랜치 → 커밋 → push → PR 생성(base: main)
     → 원래 이슈에 "PR #XX 생성 완료 (사용 모델: ...)" 댓글.
  7. `main`에는 절대 직접 푸시하지 않는다. 병합은 사용자가 승인 버튼을 누를 때만.

이 파일은 워크플로(.github/workflows/ai-worker.yml)의 `worker-pr` 잡이 실행합니다.

저장소 이름·파일 구조를 코드에 박아 두지 않습니다. 저장소 이름은 `GITHUB_REPOSITORY`에서,
구조(단일 파일 앱인지 Vite/React인지, Android 프로젝트가 함께 있는지)는 체크아웃된 파일에서
읽어 프롬프트를 만듭니다. 어느 레포에 복사해도 그 레포 기준으로 동작합니다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import free_ai  # noqa: E402

# ── 한도 ────────────────────────────────────────────────────────────────────
MAX_EDITS = 12            # 한 PR에 넣을 수 있는 치환 개수
MAX_CHANGED_FILES = 3     # 한 PR에서 바꿀 수 있는 파일 수
MAX_OLD_LEN = 8000        # old_text 최대 길이(문자)
MAX_NEW_LEN = 8000        # new_text 최대 길이(문자)
# 무료 모델(Pollinations·Groq·Gemini 무료 티어)은 40KB 안팎의 프롬프트에서 413/429로 막힌다.
# 발췌 총량과 최종 프롬프트 길이를 함께 묶어 12,000자 아래로 유지한다.
MAX_CONTEXT_CHARS = 13000  # 프롬프트에 넣는 발췌 총량(55,000 → 13,000)
MAX_PROMPT_CHARS = 12000   # 최종 프롬프트 전체 길이 상한(넘으면 발췌를 줄인다)
MIN_CONTEXT_CHARS = 7000   # 413(Too Large)일 때 2차 시도 발췌 총량
MIN_PROMPT_CHARS = 8000    # 413(Too Large)일 때 2차 시도 프롬프트 상한
EXCERPT_WINDOW = 65        # 발췌 한 구간의 줄 수(140 → 65)
MAX_TARGETS = 2            # 발췌할 파일 수
HIT_LINE_WIDTH = 160       # "키워드가 나온 다른 줄" 한 줄 최대 길이
MAX_HIT_LINES = 14         # 파일당 키워드 줄 수 상한
MAX_TOKENS = 4000

BLOCKED_PREFIXES = (".github/", "node_modules/", ".git/")
BLOCKED_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".woff", ".woff2", ".ttf")
STOPWORDS = {
    "그리고", "그런데", "그래서", "하지만", "이거", "그거", "저거", "이런", "그런", "저런",
    "해줘", "해주세요", "부탁", "부탁해", "좀", "수정", "변경", "추가", "만들어", "만들어줘",
    "the", "and", "for", "with", "from", "your", "this", "that", "please", "you", "are",
    "was", "were", "will", "would", "can", "could", "should", "have", "has", "had", "not",
    "but", "all", "any", "some", "more", "most", "other", "into", "than", "then", "them",
    "they", "their", "there", "here", "what", "which", "when", "where", "how", "why",
    "does", "did", "doing", "done", "make", "made", "need", "want", "use", "used", "using",
    "file", "code", "html", "app", "index", "worker", "worker-pr", "pr", "issue",
}


class Abort(Exception):
    """사용자에게 그대로 보여줄 중단 사유."""


# ── 셸 도우미 ───────────────────────────────────────────────────────────────
def git(*args, check=True):
    p = subprocess.run(["git", *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise Abort(
            f"`git {' '.join(args)}` 실패:\n```\n{(p.stderr or p.stdout).strip()[:800]}\n```"
        )
    return p


def env(name, default=""):
    return os.environ.get(name, default) or default


def current_build_no(root):
    """지금 빌드번호(vX.Y.Z)를 읽는다 — index.html <title> → package.json version 순서.

    두 곳 모두에 없으면 빈 문자열을 돌려주고, 그때는 PR 제목에 버전 접두어를 붙이지 않는다.
    """
    try:
        # <title>은 앞쪽 <style> 블록 뒤에 오는 경우가 있어 넉넉히 읽는다.
        head = (root / "index.html").read_text(encoding="utf-8", errors="replace")[:200000]
        m = re.search(r"<title>[^<]*?(v\d+\.\d+\.\d+)", head)
        if m:
            return m.group(1)
    except Exception as e:
        print("build number read failed:", e)
    try:
        ver = json.loads(
            (root / "package.json").read_text(encoding="utf-8", errors="replace")
        ).get("version")
        if ver:
            return "v" + str(ver).lstrip("v")
    except Exception:
        pass
    return ""


def count_lines(root, path, cap=200000):
    """파일 줄 수(읽기 실패하면 0). 프롬프트의 구조 설명에만 쓴다."""
    try:
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        return min(text.count("\n") + 1, cap)
    except Exception:
        return 0


CODE_SUFFIXES = (
    ".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".css", ".py", ".kt", ".java", ".swift", ".md", ".json",
)


def code_files(files, exclude_dirs=("tests/", "test/", ".github/")):
    out = []
    for f in files:
        if f.startswith(exclude_dirs) or not is_editable(f):
            continue
        if f.lower().endswith(CODE_SUFFIXES):
            out.append(f)
    return out


def repo_profile(root, files):
    """프롬프트에 넣을 저장소 구조 요약 — 저장소마다 파일에서 만들어 낸다."""
    lines = []
    idx = count_lines(root, "index.html") if "index.html" in files else 0
    if idx:
        if idx >= 300:
            lines.append(f"- index.html: {idx:,}줄짜리 단일 파일 웹앱 — 실제 앱 본체가 이 파일 안에 있다.")
        else:
            lines.append(f"- index.html: {idx}줄 — 화면 껍데기(마크업·스크립트 태그).")

    nested = [f for f in code_files(files) if "/" in f]
    if nested:
        nested.sort(key=lambda f: -count_lines(root, f))
        top = ", ".join(f"{f}({count_lines(root, f):,}줄)" for f in nested[:4])
        lines.append(f"- 코드 파일: {top}")
        if idx and idx < 300:
            lines.append(
                "- 실제 앱 로직은 위 코드 파일에 있다. index.html은 빌드용 껍데기이므로 로직은 코드 파일에서 고친다."
            )
    if any(f.startswith("app/src/main/") for f in files):
        lines.append("- app/ 아래에 Android 네이티브(Kotlin) 프로젝트가 함께 있다. 웹 UI는 index.html + sw.js 쪽이다.")
    if "README.md" in files:
        lines.append("- README.md: 프로젝트 설명(요청 해석에 참고).")
    return "\n".join(lines)


def norm_path(path):
    p = str(path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


# ── 이슈/요청 읽기 ──────────────────────────────────────────────────────────
def request_text():
    """이슈 제목·본문·요청 댓글을 하나로 합친 요청문(멘션은 지운다)."""
    title = env("ISSUE_TITLE")
    body = env("ISSUE_BODY")
    comment = env("COMMENT_BODY")
    parts = []
    if title:
        parts.append(f"[이슈 제목]\n{title}")
    if body:
        parts.append(f"[이슈 본문]\n{body[:6000]}")
    if comment:
        parts.append(f"[요청 댓글]\n{comment[:3000]}")
    text = "\n\n".join(parts).strip()
    # 멘션 자체는 지시 내용이 아니므로 프롬프트 잡음만 늘린다
    return re.sub(r"@worker-pr\b|@worker\b", " ", text).strip()


def keywords_of(text, limit=40):
    toks = re.findall(r"[가-힣]{2,}|[A-Za-z_][A-Za-z0-9_\-\.]{2,}", text)
    out, seen = [], set()
    for t in toks:
        low = t.lower()
        if low in STOPWORDS or low in seen:
            continue
        seen.add(low)
        out.append(t)
    out.sort(key=lambda s: -len(s))
    return out[:limit]


def line_hints(text):
    """`index.html:123`, `1234행`, `1234 line` 같은 줄 번호 언급."""
    hints = []
    for m in re.finditer(r"(\d{1,5})\s*(?:행|번째\s*줄|line)", text):
        hints.append(int(m.group(1)))
    for m in re.finditer(r"[\w./-]+\.(?:html|js|mjs|py|json):(\d{1,5})", text):
        hints.append(int(m.group(1)))
    # `index.html의 528, 8980, 4624` 처럼 파일명 뒤에 줄 번호를 나열한 경우
    for m in re.finditer(
        r"[\w./-]+\.(?:html|js|mjs|py|json)\s*(?:의|에서|:|>)\s*((?:\d{1,5}\s*[,·]\s*)+\d{1,5})",
        text,
    ):
        hints += [int(x) for x in re.findall(r"\d{1,5}", m.group(1))]
    return [h for h in hints if 1 <= h <= 200000]


def is_editable(path):
    if path.startswith(BLOCKED_PREFIXES):
        return False
    if path.lower().endswith(BLOCKED_SUFFIXES):
        return False
    return True


def default_targets(files, root):
    """요청에 파일 이름이 없을 때 고를 기본 대상.

    index.html이 있으면 넣고, 그 파일이 껍데기(60줄 미만)거나 없으면 코드 파일 중
    가장 큰 것을 함께 고른다(Vite/React처럼 실제 로직이 src/에 있는 구조 대응).
    """
    out = ["index.html"] if "index.html" in files else []
    thin = (not out) or (root is not None and count_lines(root, "index.html") < 60)
    if thin:
        cand = [f for f in code_files(files) if "/" in f]
        cand.sort(key=lambda f: -(count_lines(root, f) if root is not None else 0))
        for f in cand:
            if f not in out:
                out.append(f)
            if len(out) >= MAX_TARGETS:
                break
    if not out:
        out = [f for f in files if is_editable(f)][:1]
    return out[:MAX_TARGETS]


def detect_targets(text, files, root=None):
    low = text.lower()
    hits = []
    for f in files:
        if not is_editable(f):
            continue
        base = os.path.basename(f).lower()
        if len(base) < 4:
            continue
        if f.lower() in low:
            # 전체 경로가 적힌 파일(예: preview/index.html)
            hits.append(f)
        elif "/" not in f and base in low:
            # 루트에 있는 파일 이름이 적힌 경우(index.html 등)
            hits.append(f)
    if not hits:
        return default_targets(files, root)
    # 앱 본체(index.html)를 앞에
    hits.sort(key=lambda p: (0 if p == "index.html" else 1, len(p)))
    return hits[:MAX_TARGETS]


# ── 발췌 ────────────────────────────────────────────────────────────────────
def score_lines(lines, keywords):
    scored = []
    for i, line in enumerate(lines, 1):
        low = line.lower()
        score = 0.0
        for kw in keywords:
            if kw.lower() in low:
                score += 1.0 + min(len(kw), 20) / 20.0
        if score:
            scored.append((score, i))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return scored


def merge_ranges(ranges):
    """겹치거나 붙어 있는 줄 범위를 하나로 합친다(같은 내용을 두 번 넣지 않게)."""
    out = []
    for s, e in sorted(ranges):
        if s > e:
            continue
        if out and s <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def pick_regions(lines, keywords, hints, window=EXCERPT_WINDOW, max_regions=3):
    """관련도가 높은 곳부터 창을 잡는다(반환 순서 = 관련도 순).

    힌트(줄 번호 언급)가 있으면 힌트 주변을 먼저 잡고, 겹치는 구간은 합친다.
    창을 좁혀도 문맥이 끊기지 않도록 힌트 줄을 창의 1/3 지점에 둔다.
    """
    if hints:
        hint_ranges = []
        for h in hints:
            ln = max(1, min(int(h), len(lines)))
            start = max(1, ln - window // 3)
            end = min(len(lines), start + window - 1)
            hint_ranges.append((start, end))
        merged = merge_ranges(hint_ranges)[:max_regions]
        chosen = []
        for s, e in merged:
            inside = [h for h in hints if s <= h <= e] or [(s + e) // 2]
            chosen.append((s, e, inside[len(inside) // 2]))
    else:
        chosen = []

    if len(chosen) >= max_regions:
        return chosen

    for _, ln in score_lines(lines, keywords):
        if len(chosen) >= max_regions:
            break
        start = max(1, ln - window // 3)
        end = min(len(lines), start + window - 1)
        if any(not (end < s or start > e) for s, e, _ in chosen):
            continue
        chosen.append((start, end, ln))

    if not chosen:
        chosen = [(1, min(len(lines), window), 1)]
    return chosen


def build_excerpt(path, text, keywords, hints, max_lines, limit=None):
    """(발췌 텍스트, 이미 넣은 줄 범위 목록)

    limit: 발췌 전체 문자 상한. 넘으면 다음 구간은 넣지 않고, 첫 구간이 넘치면
    줄 수를 줄여 상한 안에 맞춘다(프롬프트가 무료 모델 한도를 넘지 않게).
    """
    lines = text.split("\n")
    out = []
    used = []
    chars = 0
    per_region = max(20, max_lines // 3)

    def render(start, end):
        block = [f"--- {path} : {start}~{end}행 (전체 {len(lines)}행) ---"]
        block.extend(f"{i:6d}| {lines[i - 1]}" for i in range(start, end + 1))
        return "\n".join(block)

    regions = pick_regions(lines, keywords, hints)
    # 구간마다 같은 문자 몫을 준다 — 힌트가 여러 곳일 때 뒤쪽 힌트가 통째로 빠지지 않게
    per_limit = max(1200, limit // max(1, len(regions))) if limit is not None else None

    for start, end, anchor in regions:
        if sum(e - s + 1 for s, e in used) >= max_lines:
            break
        end = min(end, start + per_region - 1)
        if any(not (end < s or start > e) for s, e in used):
            continue  # 이미 넣은 구간과 겹침
        caps = [c for c in (per_limit, None if limit is None else limit - chars) if c is not None]
        cap = min(caps) if caps else None
        body = render(start, end)
        # 앵커(힌트·키워드 줄)를 지우지 않도록 앵커에서 먼 쪽부터 한 줄씩 덜어낸다
        while cap is not None and end - start + 1 > 10 and len(body) > cap:
            if (anchor - start) >= (end - anchor):
                start += 1
            else:
                end -= 1
            body = render(start, end)
        if cap is not None and len(body) > cap:
            if used:
                break
            continue  # 10줄로 줄여도 넘치면 이 구간은 버린다
        out.append(body)
        used.append((start, end))
        chars += len(body) + 2
    return "\n".join(out), used


def keyword_hits(lines, keywords, exclude, limit=MAX_HIT_LINES, width=HIT_LINE_WIDTH,
                 limit_chars=None):
    """이미 넣은 구간 밖에서 키워드가 나온 줄만 추려 보여준다(찾기용)."""
    rows = []
    chars = 0
    for _, i in score_lines(lines, keywords):
        if len(rows) >= limit:
            break
        if any(s <= i <= e for s, e in exclude):
            continue
        line = lines[i - 1]
        row = f"{i:6d}| {line[:width]}" + ("  …(잘림)" if len(line) > width else "")
        if limit_chars is not None and rows and chars + len(row) + 1 > limit_chars:
            break
        rows.append((i, row))
        chars += len(row) + 1
    rows.sort()
    return [row for _, row in rows]


def build_context(root, targets, kws, hints, budget):
    """프롬프트에 넣을 발췌 묶음(문자 budget 안에서 관련도 순으로)."""
    max_lines = EXCERPT_WINDOW * 3
    n = max(1, len(targets))
    region_budget = int(budget * 0.7)  # 구간 발췌 70%
    hit_budget = budget - region_budget  # 키워드 줄 30%

    excerpts = []
    hit_sections = []
    for t in targets:
        ttext = (root / t).read_text(encoding="utf-8")
        exc, used_ranges = build_excerpt(
            t, ttext, kws, hints, max_lines, limit=region_budget // n
        )
        if exc:
            excerpts.append(exc)
        hits = keyword_hits(
            ttext.split("\n"), kws, used_ranges, limit_chars=hit_budget // n
        )
        if hits:
            hit_sections.append(f"{t} (줄번호 오름차순):\n" + "\n".join(hits))

    text = "\n\n".join(excerpts)
    if hit_sections:
        text += "\n\n[키워드가 나온 다른 줄 — 찾기용]\n" + "\n\n".join(hit_sections)
    if len(text) > budget:
        text = text[:budget] + "\n...(발췌 생략)"
    return text


def compose_prompt(text, files, targets, kws, hints, root, build_no,
                   context_cap=MAX_CONTEXT_CHARS, prompt_cap=MAX_PROMPT_CHARS):
    """(전체 프롬프트, 발췌 묶음) — 무료 모델 한도 안에 들어오게 길이를 맞춘다."""
    profile = repo_profile(root, files)
    overhead = len(build_prompt(text, files, "", build_no, profile=profile)) + 8
    budget = max(2000, min(context_cap, prompt_cap - overhead))
    excerpt_text = build_context(root, targets, kws, hints, budget)
    prompt = build_prompt(text, files, excerpt_text, build_no, profile=profile)
    if len(prompt) > prompt_cap:  # 마지막 안전장치
        keep = max(0, len(excerpt_text) - (len(prompt) - prompt_cap) - 16)
        excerpt_text = excerpt_text[:keep] + "\n...(발췌 생략)"
        prompt = build_prompt(text, files, excerpt_text, build_no, profile=profile)
    return prompt, excerpt_text



def build_prompt(text, files, excerpts, build_no, profile=""):
    repo = env("GITHUB_REPOSITORY") or "this repository"
    file_list = "\n".join(f"- {f}" for f in files[:300])
    title_prefix = f"{build_no} " if build_no else ""
    title_rule = (
        f"맨 앞에 {build_no} (이번 빌드번호) + 아이콘 1개 + 한국어 요약."
        if build_no
        else "아이콘 1개 + 한국어 한 줄 요약(버전 번호는 붙이지 않는다)."
    )
    return f"""당신은 '{repo}' 저장소를 고치는 무료 AI 코딩 워커입니다.
아래 요청을 만족하도록 **최소 수정**을 설계하고, 결과를 **JSON 하나만** 출력하세요. 설명·인사말·코드펜스 없이 JSON만.

[저장소] {repo} (공개 저장소)
{profile}
[지켜야 할 규칙]
- 요청받은 부분만 고친다. 기존 기능·디자인·함수·변수·id·localStorage 키 이름을 바꾸지 않는다.
- 파일을 통째로 다시 쓰지 않는다. 아래 발췌에서 **그대로 복사한** old_text → new_text 부분 치환만 한다.
- .github/ 아래 파일은 고칠 수 없다(권한 없음).
- 비밀값(토큰·API 키·비밀번호)을 새로 만들거나 코드에 넣지 않는다.

[요청]
{text if text else "(요청 본문이 비었습니다. 이슈 제목만으로 판단하세요.)"}

[저장소 파일 목록]
{file_list}

[관련 구간 발췌 — "줄번호| 내용" 형식, 관련도 높은 구간부터]
{excerpts}

[출력 형식 — 아래 키를 가진 JSON 객체 하나]
{{"branch_slug": "fix-header-title",
  "pr_title": "{title_prefix}🔧 무엇을 고쳤는지 한국어 한 줄",
  "summary": "무엇을 왜 어떻게 고쳤는지 한국어 2~4문장",
  "edits": [{{"path": "index.html", "old_text": "발췌에서 그대로 복사한 문자열", "new_text": "바뀐 문자열"}}]}}

[출력 규칙]
- branch_slug: 영문 소문자·숫자·하이픈, 24자 이내.
- pr_title: {title_rule}
- edits: 1~{MAX_EDITS}개. old_text는 발췌에서 **공백·들여쓰기까지 똑같이** 복사하고, 그 파일 안에서
  **정확히 한 번만** 나오는 연속 문자열이어야 한다(3~40줄 권장). 줄번호 접두어("  123| ")는 빼고 복사한다.
- 고칠 곳이 발췌 구간에 없으면 "키워드가 나온 다른 줄" 목록에서 골라도 된다. 단, 끝에 "…(잘림)"이
  붙은 줄은 잘린 것이므로 그대로 복사하지 말고, 그 줄이 들어 있는 구간이 필요하면 summary에 적어라.
- 한 줄만 old_text로 쓰려면 그 줄이 파일 전체에서 유일하게 나오는 줄이어야 한다.
- JSON 문자열 안의 줄바꿈은 \\n 으로 이스케이프한다. 따옴표는 \\" 로 이스케이프한다.
- 고칠 곳을 찾지 못했으면 edits를 빈 배열로 두고 summary에 이유를 적는다."""


# ── JSON 파싱 ───────────────────────────────────────────────────────────────
def parse_json(answer):
    s = answer.strip()
    s = re.sub(r"^```(?:json|JSON)?\s*", "", s)
    s = re.sub(r"\s*```\s*$", "", s)
    start = s.find("{")
    if start < 0:
        raise ValueError("JSON 객체를 찾지 못했습니다")
    depth, in_str, esc, end = 0, False, False, None
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end is None:
        raise ValueError("JSON이 끝나지 않았습니다(출력 잘림 의심)")
    return json.loads(s[start : end + 1])


def validate_plan(plan, files, build_no):
    if not isinstance(plan, dict):
        raise Abort("AI 응답이 JSON 객체가 아닙니다.")
    edits = plan.get("edits")
    if not isinstance(edits, list):
        raise Abort("AI 응답에 `edits` 배열이 없습니다.")
    if not edits:
        reason = plan.get("summary") or "AI가 고칠 곳을 찾지 못했습니다."
        raise Abort(f"AI가 수정안을 내지 않았습니다.\n\n> {str(reason)[:1500]}")
    if len(edits) > MAX_EDITS:
        raise Abort(f"수정안이 너무 많습니다({len(edits)}개, 최대 {MAX_EDITS}개). 요청을 더 작게 나눠 주세요.")

    paths = []
    clean = []
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            raise Abort(f"{i}번째 수정안이 객체가 아닙니다.")
        path = norm_path(e.get("path", ""))
        old = e.get("old_text")
        new = e.get("new_text")
        if not path or not isinstance(old, str) or not isinstance(new, str):
            raise Abort(f"{i}번째 수정안에 path/old_text/new_text가 빠졌습니다.")
        if path not in files:
            raise Abort(f"{i}번째 수정안의 경로 `{path}`가 저장소에 없습니다.")
        if not is_editable(path):
            raise Abort(f"{i}번째 수정안이 고칠 수 없는 경로(`{path}`)를 가리킵니다(.github/·이미지 등은 제외).")
        if not old:
            raise Abort(f"{i}번째 수정안의 old_text가 비었습니다.")
        if old == new:
            raise Abort(f"{i}번째 수정안이 아무것도 바꾸지 않습니다(old_text == new_text).")
        if len(old) > MAX_OLD_LEN or len(new) > MAX_NEW_LEN:
            raise Abort(f"{i}번째 수정안이 너무 큽니다(최대 {MAX_OLD_LEN}자). 더 작게 나눠 주세요.")
        paths.append(path)
        clean.append({"path": path, "old_text": old, "new_text": new})

    uniq = []
    for p in paths:
        if p not in uniq:
            uniq.append(p)
    if len(uniq) > MAX_CHANGED_FILES:
        raise Abort(f"한 번에 {len(uniq)}개 파일을 바꾸려 합니다(최대 {MAX_CHANGED_FILES}개).")

    plan["edits"] = clean
    default_title = f"{build_no} 🔧 자동 수정" if build_no else "🔧 자동 수정"
    plan["pr_title"] = str(plan.get("pr_title") or "").strip() or default_title
    if build_no and not re.match(r"^v\d+\.\d+\.\d+", plan["pr_title"]):
        plan["pr_title"] = f"{build_no} {plan['pr_title']}"
    plan["summary"] = str(plan.get("summary") or "").strip()
    plan["branch_slug"] = re.sub(r"[^a-z0-9-]+", "-", str(plan.get("branch_slug") or "").lower()).strip("-")[:24]
    return plan


# ── 치환 적용(전부 검증한 뒤에만 씀) ────────────────────────────────────────
def apply_edits(edits, root):
    contents = {}
    for i, e in enumerate(edits, 1):
        path = e["path"]
        if path not in contents:
            contents[path] = (root / path).read_text(encoding="utf-8")
        text = contents[path]
        count = text.count(e["old_text"])
        if count == 0:
            snippet = e["old_text"].split("\n")[0][:160]
            raise Abort(
                f"{i}번째 수정안의 `old_text`를 `{path}`에서 찾지 못했습니다.\n"
                f"찾던 첫 줄: `{snippet}`\n\n"
                "발췌와 실제 파일이 어긋났습니다(공백·줄바꿈·버전 차이). 아무 파일도 바꾸지 않았습니다."
            )
        if count > 1:
            snippet = e["old_text"].split("\n")[0][:160]
            raise Abort(
                f"{i}번째 수정안의 `old_text`가 `{path}` 안에서 {count}곳에 나옵니다(정확히 1곳이어야 함).\n"
                f"찾던 첫 줄: `{snippet}`\n\n"
                "아무 파일도 바꾸지 않았습니다. 더 넓은 구간으로 다시 요청해 주세요."
            )
        contents[path] = text.replace(e["old_text"], e["new_text"], 1)

    for path, text in contents.items():
        (root / path).write_text(text, encoding="utf-8")
    return list(contents.items())


# ── 문법 검사 ───────────────────────────────────────────────────────────────
class ScriptCollector(HTMLParser):
    """<script> 블록을 브라우저와 같은 규칙(</script>까지)으로 모은다."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.blocks = []  # (line, attrs, code)
        self._cur = None
        self._attrs = {}
        self._line = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self._cur = []
            self._attrs = {k.lower(): (v or "") for k, v in attrs}
            self._line = self.getpos()[0]

    def handle_data(self, data):
        if self._cur is not None:
            self._cur.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._cur is not None:
            self.blocks.append((self._line, self._attrs, "".join(self._cur)))
            self._cur = None
            self._attrs = {}


SKIP_SCRIPT_TYPES = {
    "application/json", "application/ld+json", "importmap", "speculationrules",
    "text/template", "text/x-template", "text/html", "text/plain",
}


def node_bin():
    return shutil.which("node") or shutil.which("nodejs")


def node_check(code, module=False):
    """(ok, message) — node가 없으면 (None, 사유)."""
    node = node_bin()
    if not node:
        return None, "node 없음"
    suffix = ".mjs" if module else ".cjs"
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "check" + suffix)
        with open(p, "w", encoding="utf-8") as f:
            f.write(code)
        r = subprocess.run([node, "--check", p], capture_output=True, text=True)
    if r.returncode == 0:
        return True, ""
    msg = (r.stderr or r.stdout).strip().split("\n")
    msg = "\n".join(m for m in msg if m.strip() and not m.startswith("node:") and "at " not in m[:4])
    return False, msg[:600]


def check_js_block(code, module):
    ok, msg = node_check(code, module=module)
    if ok in (True, None):
        return ok, msg
    if not module and re.search(r"^\s*(import|export)\b", code, re.M):
        ok2, msg2 = node_check(code, module=True)
        if ok2:
            return True, ""
        return False, msg2 or msg
    return False, msg


def syntax_check(path, root, node_available):
    """(ok, 상세문자열)"""
    full = root / path
    low = path.lower()
    text = full.read_text(encoding="utf-8", errors="replace")

    if low.endswith((".html", ".htm")):
        col = ScriptCollector()
        col.feed(text)
        checked = 0
        for line, attrs, code in col.blocks:
            if "src" in attrs:
                continue
            stype = (attrs.get("type") or "").strip().lower()
            if stype in SKIP_SCRIPT_TYPES or stype.startswith("text/template"):
                continue
            if not code.strip():
                continue
            is_module = stype == "module"
            if not node_available:
                return None, "<script> 블록 검사 건너뜀(node 없음)"
            ok, msg = check_js_block(code, is_module)
            checked += 1
            if ok is False:
                return False, f"{path} <script> 블록(시작 {line}행) 문법 오류:\n```\n{msg}\n```"
        return True, f"{path}: <script> {checked}개 블록 통과"

    if low.endswith((".js", ".mjs", ".cjs")):
        if not node_available:
            return None, f"{path}: 검사 건너뜀(node 없음)"
        ok, msg = check_js_block(text, low.endswith(".mjs"))
        if ok is False:
            return False, f"{path} 문법 오류:\n```\n{msg}\n```"
        return True, f"{path}: node --check 통과"

    if low.endswith(".py"):
        import ast

        try:
            ast.parse(text, filename=path)
        except SyntaxError as e:
            return False, f"{path} 문법 오류: {e.msg} ({e.lineno}행)"
        return True, f"{path}: ast.parse 통과"

    if low.endswith(".json"):
        try:
            json.loads(text)
        except Exception as e:
            return False, f"{path} JSON 오류: {e}"
        return True, f"{path}: JSON 통과"

    return None, f"{path}: 검사 대상 아님"


# ── GitHub API ──────────────────────────────────────────────────────────────
def gh_api(method, path, payload=None):
    import urllib.request

    token = env("GH_TOKEN")
    repo = env("GITHUB_REPOSITORY")
    url = f"https://api.github.com/repos/{repo}/{path.lstrip('/')}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": free_ai.DEFAULT_USER_AGENT,
        },
        method=method,
    )
    with urllib.request.urlopen(req, timeout=45) as r:
        body = r.read().decode()
    return json.loads(body) if body.strip() else {}


def comment_on_issue(body):
    try:
        gh_api("POST", f"issues/{env('ISSUE_NUMBER')}/comments", {"body": body})
    except Exception as e:
        print("Failed to post comment:", e)


# ── 메인 ────────────────────────────────────────────────────────────────────
def main():
    actor = env("GITHUB_ACTOR")
    if actor and actor != env("GITHUB_REPOSITORY_OWNER") and env("GITHUB_EVENT_NAME") != "workflow_dispatch":
        print("Actor not allowed:", env("GITHUB_ACTOR"))
        return 0

    root = Path.cwd()
    issue_no = env("ISSUE_NUMBER", "0")
    build_no = env("BUILD_NUMBER") or current_build_no(root)
    text = request_text()

    files = [
        f
        for f in git("-c", "core.quotepath=false", "ls-files").stdout.splitlines()
        if f.strip()
    ]
    targets = detect_targets(text, files, root)
    if not targets:
        comment_on_issue("🤖 ❌ **PR 생성 중단** — 고칠 파일을 정하지 못했습니다(저장소 파일 목록이 비었습니다).")
        return 1

    kws = keywords_of(text)
    hints = line_hints(text)
    prompt, excerpt_text = compose_prompt(
        text, files, targets, kws, hints, root, build_no,
        MAX_CONTEXT_CHARS, MAX_PROMPT_CHARS,
    )
    print(
        f"prompt chars={len(prompt)} excerpt chars={len(excerpt_text)} "
        f"targets={targets} keywords={kws[:10]} hints={hints}"
    )

    answer, used, attempts = free_ai.ask(prompt, max_tokens=MAX_TOKENS, temperature=0.15)
    print("attempts:", free_ai.attempts_line(attempts))

    # 413 Payload Too Large — 한 단계 더 줄인 발췌로 1회만 재시도한다.
    if not answer and any("413" in str(v) for _, v in attempts):
        print(f"413 감지 — 발췌를 {MIN_CONTEXT_CHARS}자로 줄여 1회 재시도")
        prompt, excerpt_text = compose_prompt(
            text, files, targets, kws, hints, root, build_no,
            MIN_CONTEXT_CHARS, MIN_PROMPT_CHARS,
        )
        print(f"retry prompt chars={len(prompt)} excerpt chars={len(excerpt_text)}")
        answer, used, attempts = free_ai.ask(
            prompt, max_tokens=MAX_TOKENS, temperature=0.1
        )
        print("attempts(retry):", free_ai.attempts_line(attempts))

    if not answer:
        comment_on_issue(
            "🤖 ❌ **PR 생성 중단** — 무료 AI 호출이 모두 실패했습니다.\n\n"
            f"시도 결과: `{free_ai.attempts_line(attempts)}`"
        )
        return 1

    try:
        plan = parse_json(answer)
    except Exception as e:
        # 출력이 잘린 제공자는 건너뛰고, 발췌를 줄여 한 번만 더 시도한다
        skip = tuple(
            k for k, v in attempts if "잘림" in str(v)
        )
        print("JSON parse failed:", e, "skip:", skip)
        prompt2, _ = compose_prompt(
            text, files, targets, kws, hints, root, build_no,
            MIN_CONTEXT_CHARS, MIN_PROMPT_CHARS,
        )
        prompt2 += "\n\n(발췌를 더 줄였습니다. edits는 꼭 필요한 것만, JSON 하나만 출력하세요.)"
        answer2, used2, attempts2 = free_ai.ask(
            prompt2, max_tokens=MAX_TOKENS, temperature=0.0, skip=skip
        )
        attempts = attempts + attempts2
        print("attempts(2):", free_ai.attempts_line(attempts))
        try:
            plan = parse_json(answer2 or "")
            used = used2
        except Exception as e2:
            comment_on_issue(
                "🤖 ❌ **PR 생성 중단** — 무료 AI가 올바른 JSON을 내지 못했습니다.\n\n"
                f"- 1차: {e}\n- 2차: {e2}\n- 모델: {used or '없음'}\n\n"
                f"<details><summary>모델 원문(앞부분)</summary>\n\n```\n{(answer or '')[:1500]}\n```\n</details>\n\n"
                f"시도 결과: `{free_ai.attempts_line(attempts)}`"
            )
            return 1

    try:
        plan = validate_plan(plan, files, build_no)

        # 1) 치환 적용(전부 검증 통과해야 실제로 씀)
        changed = apply_edits(plan["edits"], root)

        # 2) 문법 검사 — 실패하면 되돌리고 중단
        node_available = bool(node_bin())
        notes = []
        for path, _ in changed:
            ok, detail = syntax_check(path, root, node_available)
            notes.append(("통과" if ok else "실패" if ok is False else "건너뜀", detail))
            if ok is False:
                git("checkout", "--", *[p for p, _ in changed], check=False)
                comment_on_issue(
                    "🤖 ❌ **PR 생성 중단** — 수정안이 문법 검사를 통과하지 못했습니다. "
                    "커밋/PR을 만들지 않고 수정을 되돌렸습니다.\n\n"
                    f"{detail}\n\n- 모델: {used}\n- 대상: {', '.join(p for p, _ in changed)}"
                )
                return 1

        # 3) 브랜치·커밋
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        branch = f"worker-pr/issue-{issue_no}-{ts}"
        if plan.get("branch_slug"):
            branch += f"-{plan['branch_slug']}"
        git("config", "user.name", "free-ai-worker")
        git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        git("checkout", "-B", branch)
        changed_paths = [p for p, _ in changed]
        git("add", "--", *changed_paths)
        diffstat = git("diff", "--cached", "--numstat").stdout.strip()
        git("commit", "-m", plan["pr_title"])
        commit = git("rev-parse", "HEAD").stdout.strip()

        push = git("push", "origin", f"HEAD:refs/heads/{branch}", check=False)
        if push.returncode != 0:
            detail = (push.stderr or push.stdout).strip()[:800]
            comment_on_issue(
                "🤖 ❌ **PR 생성 중단** — 브랜치 push가 거부되었습니다.\n\n"
                f"```\n{detail}\n```\n\n"
                "저장소 Settings → Actions → General → Workflow permissions 가 "
                "**Read and write permissions** 인지 확인해 주세요. "
                "(수정 내용은 워크플로 실행 작업공간에만 남아 있고 main에는 아무것도 반영되지 않았습니다.)"
            )
            return 1

        # 4) PR 생성
        edit_summary = "\n".join(
            f"- `{e['path']}` — 치환 {sum(1 for x in plan['edits'] if x['path'] == e['path'])}곳"
            for e in [{"path": p} for p in dict.fromkeys(changed_paths)]
        )
        stat_lines = "\n".join(
            f"- `{p}`: +{a} / -{d}" for a, d, p in (l.split("\t") for l in diffstat.splitlines() if l.count("\t") == 2)
        )
        check_summary = "\n".join(f"- {d}" for _, d in notes)
        # 본문 맨 아래의 `Closes #N`은 GitHub이 PR 병합 때 그 이슈를 자동으로 닫게 하는 연결선이다.
        # 모델이 본문을 어떻게 쓰든 빠지지 않도록, 모델 출력에 맡기지 않고 여기서 결정적으로 붙인다.
        pr_body = f"""## 🤖 무료 AI 자동 PR (worker-pr 모드)

이슈 #{issue_no} 의 요청으로 **{used}** 가 코드를 고쳐 자동으로 만든 PR입니다.
`main`에 직접 푸시하지 않았습니다. **미리보기 → 변경 요약 → 최종 승인(병합)** 순서로 확인해 주세요.

### 요청
{(env("ISSUE_TITLE") or "")}
{("> " + env("COMMENT_BODY")[:800].replace(chr(10), chr(10) + "> ")) if env("COMMENT_BODY") else ""}

### 모델이 정리한 수정 내용
{plan["summary"] or "(요약 없음)"}

### 바뀐 파일
{stat_lines or edit_summary}

### 검증
- `old_text` 정확 일치 **1곳** 확인 후 치환 ({len(plan["edits"])}곳)
{check_summary}
- 브랜치: `{branch}` · 커밋: `{commit[:10]}`

<details><summary>무료 AI 체인 시도 결과</summary>

`{free_ai.attempts_line(attempts)}`

</details>

🤖 이 PR은 사용자가 승인 버튼을 누를 때만 병합합니다. 문제가 있으면 이 브랜치를 지우면 됩니다.

Closes #{issue_no}"""
        try:
            pr = gh_api(
                "POST",
                "pulls",
                {"title": plan["pr_title"], "head": branch, "base": "main", "body": pr_body},
            )
        except urllib.error.HTTPError as e:
            if e.code == 403:
                # 기본값이 꺼져 있는 저장소가 흔하다(2026-12 확인: 주력 레포 6곳 모두 꺼져 있었음).
                comment_on_issue(
                    "🤖 ❌ **PR 생성 중단** — 브랜치는 올렸지만 PR 생성 권한이 없습니다(HTTP 403).\n\n"
                    "저장소 **Settings → Actions → General → Allow GitHub Actions to create "
                    "and approve pull requests** 를 켜 주세요. 그 뒤 같은 브랜치에서 다시 요청하거나 "
                    "GitHub의 Compare 화면에서 직접 PR을 열면 됩니다.\n\n"
                    f"- 브랜치: `{branch}` (이미 푸시됨)\n"
                    f"- 제목: {plan['pr_title']}\n"
                    f"- 수정: {', '.join(changed_paths)}"
                )
                return 1
            raise
        pr_no = pr.get("number")
        pr_url = pr.get("html_url") or f"https://github.com/{env('GITHUB_REPOSITORY')}/pull/{pr_no}"

        comment_on_issue(
            f"🤖 **PR #{pr_no} 생성 완료** (사용 모델: {used})\n\n"
            f"- {pr_url}\n"
            f"- 브랜치: `{branch}`\n"
            f"- 제목: {plan['pr_title']}\n"
            f"- 수정: {', '.join(changed_paths)}\n\n"
            f"{plan['summary']}\n\n"
            f"<details><summary>무료 AI 체인 시도 결과</summary>\n\n`{free_ai.attempts_line(attempts)}`\n\n</details>\n\n"
            "`main`에는 직접 푸시하지 않았습니다. 변경 내용을 확인한 뒤 승인(병합)해 주세요."
        )
        print("Created PR", pr_no, pr_url)
        return 0
    except Abort as e:
        git("checkout", "--", ".", check=False)
        comment_on_issue(f"🤖 ❌ **PR 생성 중단**\n\n{e}\n\n- 모델: {used}\n- main에는 아무것도 반영되지 않았습니다.")
        return 1
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        git("checkout", "--", ".", check=False)
        comment_on_issue(
            f"🤖 ❌ **PR 생성 중 오류** — `{type(e).__name__}: {str(e)[:500]}`\n\n"
            "main에는 아무것도 반영되지 않았습니다. 워크플로 실행 로그를 확인해 주세요."
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
