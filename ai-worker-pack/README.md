# 🤖 AI 워커 팩 (ai-worker-pack)

`builder-a4u`의 **🤖 AI 워커 세팅 마법사**가 이 폴더를 원본으로 읽어, 사용자가 고른 레포에
`.github/` 파일 6개를 그대로 커밋합니다. 어느 레포에 붙여도 그 레포 기준으로 동작하도록
저장소 이름·파일 구조를 코드에 박아 두지 않은 범용 세트입니다.

## 들어 있는 파일

| 경로 | 역할 |
|---|---|
| `.github/workflows/ai-worker.yml` | 이슈 본문·댓글의 `@worker` → 무료 AI 답변 댓글, `@worker-pr` → 코드 수정 브랜치·PR |
| `.github/workflows/claude.yml` | `@claude` → Anthropic Claude Code Action (종량제, `ANTHROPIC_API_KEY` + Claude GitHub App 필요) |
| `.github/scripts/free_ai.py` | 무료 AI 5중 폴백 체인 (Gemini → Groq → OpenRouter :free → Cloudflare Workers AI → Pollinations 익명) |
| `.github/scripts/worker_answer.py` | `@worker` 답변 워커 |
| `.github/scripts/worker_pr.py` | `@worker-pr` 코드 수정 + 문법 검사(`node --check`, `ast.parse`) 후 PR |
| `.github/scripts/.gitignore` | `__pycache__/`, `*.pyc` |

## 규칙

- **무료 워커는 API 키가 없어도 동작합니다.** 마지막 단계(Pollinations)가 키를 쓰지 않습니다.
  키가 있으면 Gemini·Groq·OpenRouter·Cloudflare 순서로 먼저 시도합니다.
- 워크플로 트리거는 **저장소 소유자(`github.repository_owner`)의 글만** 실행합니다(토큰 남용 방지).
- 워커는 `main`에 직접 커밋하지 않습니다. PR까지만 만들고 병합은 사람이 승인합니다.
- 키는 절대 이 폴더에 넣지 않습니다. 레포/조직 **Secrets**에만 둡니다.

## 이 폴더를 고칠 때

1. 여기(`ai-worker-pack/`)를 고친다 — 이 폴더가 **배포 원본**이다.
2. 이 저장소 자신이 쓰는 `.github/` 사본과 내용이 갈라지지 않게 함께 맞춘다.
3. `main`에 병합되면 마법사는 그때부터 새 파일을 내려준다(폰에는 `localStorage` 캐시가 있어
   마법사의 [팩 새로고침]을 한 번 누르면 즉시 반영).

마법사는 `raw.githubusercontent.com/apoco211/builder-a4u/main/ai-worker-pack/...` → (실패 시)
GitHub Contents API → (실패 시) 폰 캐시 순서로 읽습니다. 브랜치와 무관하게 항상 `main` 기준입니다.
