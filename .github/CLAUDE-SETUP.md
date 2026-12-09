# @claude 사용 설정 안내 (한 번만 하면 됨)

`.github/workflows/claude.yml` 은 **이슈나 PR 댓글에 `@claude` 라고 쓰면 클로드 코드가 대신 코드를 보고 고쳐 주는** 워크플로입니다.
앱(`index.html`)은 전혀 건드리지 않습니다. 설정 파일만 추가된 것입니다.

**준비물은 딱 하나 — Anthropic API 키.** GitHub 저장소 Secret 에 한 번만 넣으면 바로 쓸 수 있습니다.

---

## 1. Anthropic API 키 만들기 (5분)

1. 폰 브라우저에서 `console.anthropic.com` → 로그인 (구글 계정으로 가능)
2. 왼쪽 메뉴 **API Keys** → **Create Key** → 이름은 아무거나(예: `builder-a4u-github`)
3. `sk-ant-...` 로 시작하는 문자열이 **한 번만** 보입니다. 그때 복사해서 임시 메모에 붙여 두세요. 창을 닫으면 다시 볼 수 없습니다(새로 만들면 됩니다).
4. **Billing** 에서 크레딧을 최소 금액으로 충전합니다.

> ⚠️ **Claude Pro/Max 구독과 API 는 별개입니다.** 구독을 쓰고 있어도 API 는 따로 충전해야 하고, 쓴 만큼(토큰 단위) 과금됩니다. 요금표는 콘솔 Billing 화면의 현재 값을 확인하세요.
> ⚠️ **키는 절대 채팅·이슈·PR·스크린샷에 쓰지 마세요.** 이 저장소는 공개라 키가 새면 바로 타인이 씁니다. 새면 콘솔에서 그 키를 지우고 새로 만들면 됩니다.

## 2. GitHub 저장소에 키 등록 (2분, 폰에서 가능)

1. `github.com/apoco211/builder-a4u` → **Settings**
2. 왼쪽 **Secrets and variables** → **Actions**
3. 초록 **New repository secret**
4. **Name**: `ANTHROPIC_API_KEY` (대소문자·밑줄까지 똑같이)
5. **Secret**: 복사해 둔 `sk-ant-...` 붙여넣기 → **Add secret**

끝입니다. 이제부터 `@claude` 가 동작합니다.

## 3. 쓰는 법

**① 이슈에서 (가장 편함)**
- **Issues → New issue** → 제목: `로그인 화면에서 오류` → 본문에 이렇게:

```
@claude 로그인 화면에서 저장이 안 되는 문제를 확인해서 고쳐 주세요.
원인과 고친 내용을 이슈에 댓글로 남겨 주세요.
```

- 저장하면 Actions 탭에 실행이 뜨고, 클로드가 **조사 결과를 이슈 댓글로** 답니다. 코드를 고쳐야 하면 **새 브랜치 + PR 초안**을 만들고 PR 링크를 댓글에 남깁니다.
- **병합은 자동으로 하지 않습니다.** 저장소 규칙(CLAUDE.md)대로 영우 님이 PR 화면에서 승인 버튼을 눌러야 반영됩니다.

**② PR 댓글에서**
- 열려 있는 PR 에 댓글로:

```
@claude 이 PR의 변경 내용을 요약하고, 위험한 부분이 있으면 짚어 주세요.
```

**③ 코드 리뷰 줄 댓글에서**
- PR **Files changed** 에서 특정 줄에 댓글을 달고 `@claude 이 줄 왜 이렇게 했는지 설명해 줘` 처럼 쓰면 그 줄을 기준으로 답합니다.

> `@claude` 는 **영우 님(`apoco211`) 계정으로 쓴 요청일 때만** 실행됩니다. 다른 사람이 이슈나 댓글에 `@claude` 를 써도 아무 일도 일어나지 않고, API 사용료도 나가지 않습니다.

## 4. 안전장치 (이 워크플로에 이미 들어 있음)

| 장치 | 하는 일 |
|---|---|
| 소유자 확인 (`github.event.comment.user.login == 'apoco211'`, `github.event.issue.user.login == 'apoco211'`) | 영우 님 요청일 때만 실행. 타인이 키를 태워 쓰는 것을 막음 |
| `@claude` 문구 확인 | 아무 댓글에나 반응하지 않음 |
| 권한 최소화 (`contents/pull-requests/issues` 쓰기만) | 저장소 설정·시크릿·다른 저장소는 못 건드림 |
| `--max-turns 15` | 한 번 실행이 끝없이 돌아 요금이 새는 것을 막음 |
| `timeout-minutes: 30` | 30분 넘으면 자동 종료 |
| 포크 PR 무시 (액션 기본값) | 남의 저장소에서 온 코드로는 실행되지 않음 |
| 봇 무시 (액션 기본값) | 다른 앱이 트리거하지 못함 |

## 5. 돈과 한도

- **GitHub Actions**: 공개 저장소는 실행 시간이 무료입니다(별도 한도 없음).
- **Anthropic API**: 쓴 토큰만큼 과금. 위 설정은 요청 1건당 최대 15턴이라 폭주하지 않습니다.
- 콘솔 → **Usage** 에서 지출을 보고, **Billing → Limits** 에서 월 상한을 걸어 두면 안전합니다(권장: 처음엔 낮게).
- 크레딧이 바닥나면 실행은 실패하고 Actions 로그에 그 사실이 남습니다(돈이 더 나가지 않습니다).

## 6. 안 될 때

| 증상 | 확인 |
|---|---|
| `@claude` 를 썼는데 실행이 안 뜸 | ① 내 계정(`apoco211`)으로 썼는지 ② 댓글에 정확히 `@claude` 가 있는지 ③ **Actions** 탭에서 워크플로가 **Disabled** 는 아닌지 |
| 실행됐는데 빨간 X | Actions → 그 실행 → 로그 확인. `ANTHROPIC_API_KEY` 관련 오류면 2번 Secret 이름·값을 다시 확인 |
| `credit balance is too low` | 콘솔 Billing 에서 충전 |
| 클로드가 아무것도 안 고침 | 요청이 넓어서 그럴 수 있습니다. "이 파일, 이 화면만" 처럼 범위를 좁혀 다시 요청 |
| 그만 쓰고 싶다 | Settings → Actions → **Claude Code** → `Disable` (또는 Secret 삭제) |

## 7. 참고

- 이 액션의 공식 문서: `github.com/anthropics/claude-code-action`
- 이 저장소의 작업 규칙은 루트의 `CLAUDE.md` 를 따릅니다 — 브랜치·PR 규칙, `main` 직접 푸시 금지, AI 자체 병합 금지가 그대로 적용됩니다.
- 버전: `anthropics/claude-code-action@v1` (2026-12-09 기준 최신 안정 태그 `v1.0.296`, `@v1` 은 그 계열을 자동으로 따라갑니다).
