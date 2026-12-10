#!/usr/bin/env python3
"""@worker — 이슈/댓글의 요청에 무료 AI로 답하고 이슈에 댓글을 남긴다.

워크플로(.github/workflows/ai-worker.yml)의 `worker` 잡이 이 파일만 호출한다.
  · 이슈 제목·본문·요청 댓글 + 저장소 파일 구조(README 앞부분, 요청에 나온 파일 앞부분) → free_ai.ask()
  · API 키가 없어도 마지막 단계(Pollinations 익명 무료)로 동작한다
  · DRY_RUN=1 이면 댓글을 달지 않고 답변만 출력한다(로컬 점검용)

저장소 이름·파일 구조를 코드에 박아 두지 않는다. 어느 레포에 복사해도 그 레포 기준으로 답한다.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import free_ai  # noqa: E402

MAX_FILE_LIST = 120        # 프롬프트에 넣을 파일 목록 수
README_CHARS = 3000        # README 앞부분 글자 수
EXCERPT_CHARS = 8000       # 요청에 나온 파일 하나의 앞부분 글자 수
FALLBACK_CHARS = 6000      # 파일 이름이 요청에 없을 때 앱 본체 앞부분 글자 수
MAX_EXCERPTS = 2           # 함께 보낼 파일 개수
README_NAMES = ("README.md", "README.txt", "readme.md", "README")
PRIMARY_NAMES = ("index.html", "src/App.jsx", "app.js", "main.js")
TEXT_SUFFIXES = (
    ".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css",
    ".json", ".md", ".py", ".yml", ".yaml", ".txt", ".swift", ".kt", ".java",
)


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def repo_root() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


def tracked_files() -> list[str]:
    """저장소에 있는 파일 목록(git 기준). git이 없으면 디렉터리를 훑는다."""
    try:
        out = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files"],
            capture_output=True, text=True, check=True,
        ).stdout
        files = [f for f in out.splitlines() if f.strip()]
        if files:
            return files
    except Exception as e:  # noqa: BLE001
        print("git ls-files 실패:", e)
    root = repo_root()
    found = []
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "dist", "build")]
        for n in names:
            found.append(os.path.relpath(os.path.join(base, n), root).replace("\\", "/"))
    return sorted(found)


def read_head(path: str, chars: int) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(chars)
    except FileNotFoundError:
        return ""
    except Exception as e:  # noqa: BLE001
        print("읽기 실패", path, e)
        return ""


def read_readme() -> str:
    root = repo_root()
    for name in README_NAMES:
        body = read_head(os.path.join(root, name), README_CHARS)
        if body:
            return body
    return ""


def primary_excerpt(files: list[str]) -> str:
    """파일 이름이 요청에 없을 때는 앱 본체 앞부분을 보여 준다(코드 맥락 없이 답하지 않게)."""
    root = repo_root()
    for name in PRIMARY_NAMES:
        if name in files:
            body = read_head(os.path.join(root, name), FALLBACK_CHARS)
            if body:
                return f"\n[파일 {name} 앞부분]\n{body}\n"
    for f in files:
        if f.lower().endswith(TEXT_SUFFIXES) and not f.startswith(".github/"):
            body = read_head(os.path.join(root, f), FALLBACK_CHARS)
            if body:
                return f"\n[파일 {f} 앞부분]\n{body}\n"
    return ""


def mentioned_excerpts(request: str, files: list[str]) -> str:
    """요청에 파일 이름이 나오면 그 파일 앞부분을, 없으면 앱 본체 앞부분을 함께 보낸다."""
    root = repo_root()
    low = request.lower()
    picked = []
    for f in files:
        if len(picked) >= MAX_EXCERPTS:
            break
        base = os.path.basename(f).lower()
        if len(base) < 4 or not f.lower().endswith(TEXT_SUFFIXES):
            continue
        if f.lower() in low or ("/" not in f and base in low):
            body = read_head(os.path.join(root, f), EXCERPT_CHARS)
            if body:
                picked.append(f"\n[파일 {f} 앞부분]\n{body}\n")
    return "".join(picked) or primary_excerpt(files)


def build_prompt(request_parts: dict[str, str], files: list[str]) -> str:
    repo = env("GITHUB_REPOSITORY", "이 저장소")
    request = "\n".join(x for x in request_parts.values() if x)
    file_list = "\n".join(f"- {f}" for f in files[:MAX_FILE_LIST])
    readme = read_readme()

    guide = (
        f"당신은 '{repo}' 저장소의 무료 AI 워커입니다. 한국어로 간결하고 실용적으로 답하세요.\n"
        "코드를 고치는 것이 아니라 이슈에 답하는 역할입니다(코드 수정은 @worker-pr 담당).\n"
        "아래 저장소 정보에 없는 사실을 만들지 말고, 확실하지 않으면 '확인 필요'라고 적으세요.\n"
    )
    parts = [guide]
    if readme:
        parts.append(f"\n[README 앞부분]\n{readme}\n")
    parts.append(f"\n[저장소 파일 목록]\n{file_list}\n")
    excerpts = mentioned_excerpts(request, files)
    if excerpts:
        parts.append(excerpts)
    parts.append(
        "\n[요청]\n"
        + "\n".join(
            f"[{label}]\n{text[:3000]}" for label, text in request_parts.items() if text
        )
    )
    return "\n".join(parts)


def post_comment(body: str) -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    number = env("ISSUE_NUMBER")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues/{number}/comments",
        data=json.dumps({"body": body}).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Content-Type": "application/json",
            "User-Agent": free_ai.DEFAULT_USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        print("댓글 등록:", r.status)


def main() -> int:
    parts = {
        "이슈 제목": env("ISSUE_TITLE"),
        "이슈 본문": env("ISSUE_BODY"),
        "요청 댓글": env("COMMENT_BODY"),
    }
    if not any(parts.values()):
        print("요청 내용이 없습니다.")
        return 0

    prompt = build_prompt(parts, tracked_files())
    print(f"prompt chars={len(prompt)}")
    answer, used, attempts = free_ai.ask(prompt, max_tokens=2500)
    print("제공자 시도:", free_ai.attempts_line(attempts))

    failed = not answer
    if failed:
        answer = "무료 AI 워커 호출에 모두 실패했습니다: " + free_ai.attempts_line(attempts)
        used = "오류"

    text = f"🤖 **{used}**\n\n{answer}"
    if env("DRY_RUN") == "1":
        print(text)
    else:
        post_comment(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
