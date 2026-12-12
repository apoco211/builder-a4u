# 🤖 AI 워커 팩 (ai-worker-pack)

`builder-a4u`의 **🤖 AI 워커 세팅 마법사**가 이 폴더를 원본으로 읽어, 사용자가 고른 레포에
`.github/` 파일 7개를 그대로 커밋합니다. 어느 레포에 붙여도 그 레포 기준으로 동작하도록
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
| `.github/PULL_REQUEST_TEMPLATE.md` | PR 본문 템플릿 (처리 주체 `[AI:____]` 태그) |

## 규칙

- **무료 워커는 API 키가 없어도 동작합니다.** 마지막 단계(Pollinations)가 키를 쓰지 않습니다.
  키가 있으면 Gemini·Groq·OpenRouter·Cloudflare 순서로 먼저 시도합니다.
- 워크플로 트리거는 **저장소 소유자(`github.repository_owner`)의 글만** 실행합니다(토큰 남용 방지).
- 워커는 `main`에 직접 커밋하지 않습니다. PR까지만 만들고 병합은 사람이 승인합니다.
- 키는 절대 이 폴더에 넣지 않습니다. 레포/조직 **Secrets**에만 둡니다.

## 마법사가 읽는 순서

1. **폰 캐시** (`localStorage: builder_ai_worker_pack_v1`, 24시간 이내면 재사용)
2. **raw.githubusercontent.com/apoco211/builder-a4u/main/ai-worker-pack/…**
3. **GitHub Contents API** (같은 경로, `ref=main`)
4. **index.html 내장 사본** — 이 폴더를 gzip+base64로 구워 넣은 4순위 사본
   (`DecompressionStream`을 지원하는 브라우저에서만)
5. 3번까지 오래된 캐시가 있으면 그것

브랜치와 무관하게 항상 `main` 기준이라, 어느 브랜치에서 빌더를 켜도 같은 파일이 깔립니다.
원격이 모두 막히는 환경(오프라인·병합 전 미리보기·사내망)에서도 4순위 사본으로 설치됩니다.

## 이 폴더를 고칠 때 (3단계)

1. 여기(`ai-worker-pack/`)를 고친다 — 이 폴더가 **배포 원본**이다.
2. 이 저장소 자신이 쓰는 `.github/` 사본도 같이 맞춘다(갈라지면 사용자마다 다른 워커가 깔린다).
3. **내장 사본을 다시 굽는다** — 저장소 루트에서:
   ```bash
   python3 ai-worker-pack/embed_ai_worker_pack.py
   ```
   `index.html`의 `AIW_PACK_EMBED_START` ~ `AIW_PACK_EMBED_END` 사이가 새 팩으로 바뀐다.
   (이 단계를 잊으면 병합 전 미리보기·오프라인 설치에서 옛 팩이 나간다.)
4. `main`에 병합되면 그때부터 새 파일을 내려준다(폰에 캐시가 있으면 [팩 새로고침] 한 번).
