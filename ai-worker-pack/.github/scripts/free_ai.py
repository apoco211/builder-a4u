#!/usr/bin/env python3
"""무료 AI 체인 (재사용 모듈).

순서는 `.github/workflows/ai-worker.yml`의 @worker 5중 폴백과 같습니다.
이 파일은 저장소에 상관없이 그대로 쓸 수 있는 공용 모듈입니다(하드코딩된 저장소 이름 없음).

  1. Gemini 무료 티어   (GEMINI_API_KEY)      — 모델 목록을 조회해 flash-lite 계열부터 시도
  2. Groq 무료 티어     (GROQ_API_KEY)        — 모델 목록을 조회해 llama 70b 계열부터 시도
  3. OpenRouter :free   (OPENROUTER_API_KEY)  — 무료 모델만 골라 시도 (429/402면 다음 단계)
  4. Cloudflare Workers AI (CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID)
  5. Pollinations       (키 불필요·익명 무료)

키가 없는 단계는 조용히 건너뜁니다. 어떤 단계가 어떻게 됐는지는 돌려주는
`attempts` 목록에 남겨 이슈 댓글에 그대로 붙일 수 있게 합니다.

`ai-worker.yml`의 @worker 잡과 @worker-pr(`worker_pr.py`) 모두 이 모듈을 그대로 씁니다.
워크플로 안에 체인을 다시 인라인으로 복사하지 마세요 — 체인 정의는 이 파일 한 곳입니다.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

OR_MODELS_URL = "https://openrouter.ai/api/v1/models"
OR_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
CF_RUN_URL = "https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{model}"
# Cloudflare Workers AI 텍스트 모델 — deprecated 되지 않은 소형 모델.
# 무료 한도: 하루 10,000 뉴런 / 분당 300회. 모델이 사라지면 이 줄만 교체하세요.
CF_MODELS = (
    "@cf/meta/llama-4-scout-17b-16e-instruct",
    "@cf/google/gemma-4-26b-a4b-it",
)
CF_ACCEPT = "application/json"


def _code(e):
    return getattr(e, "code", None) or getattr(e, "errno", None) or type(e).__name__


# User-Agent가 없는 요청은 Groq 앞단 Cloudflare WAF가 봇으로 보고 `403 Error 1010`으로 막는다.
# 모든 요청에 기본 UA를 붙이고, 호출부가 직접 넘긴 UA가 있으면 그 값을 그대로 쓴다.
# 저장소 이름은 실행 중인 저장소에서 읽는다(어느 레포에 붙여도 그 레포 이름으로 나간다).
REPO_SLUG = (os.environ.get("GITHUB_REPOSITORY") or "free-ai-worker").strip()
DEFAULT_USER_AGENT = f"{REPO_SLUG}-worker/1.0"


def _with_default_ua(headers):
    h = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in h):
        h["User-Agent"] = DEFAULT_USER_AGENT
    return h


def _get_json(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=_with_default_ua(headers))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _post_json(url, payload, headers=None, timeout=60):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=_with_default_ua(h)
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


# 텍스트 생성 채팅에 쓸 수 없는 모델(이미지·TTS·오디오·임베딩·AQA·Imagen·Veo·로보틱스)은
# 모델 목록에 있어도 호출하면 400이 나므로 후보에서 뺀다.
GEMINI_NON_CHAT_MARKERS = (
    "-image",
    "-tts",
    "-audio",
    "embedding",
    "aqa",
    "imagen",
    "veo",
    "robotics",
)


def _gemini_chat_models(models):
    """모델 목록에서 텍스트 채팅 후보만 골라 flash-lite 계열 우선으로 정렬한다."""
    names = []
    for m in models or []:
        if "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        name = str(m.get("name") or "").split("/")[-1]
        if not name:
            continue
        low = name.lower()
        if any(mk in low for mk in GEMINI_NON_CHAT_MARKERS):
            continue
        names.append(name)
    names.sort(
        key=lambda n: (
            0 if ("flash-lite" in n or "hydrogen" in n) else 1 if "flash" in n else 2,
            n,
        )
    )
    return names


# ── 1. Gemini ────────────────────────────────────────────────────────────────
def _try_gemini(prompt, max_tokens, temperature, attempts):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        attempts.append(("Gemini", "키 없음(건너뜀)"))
        return None, None

    candidates = []
    err = ""
    try:
        data = _get_json(f"https://generativelanguage.googleapis.com/v1beta/models?key={key}")
        candidates = _gemini_chat_models(data.get("models") or [])
    except Exception as e:
        print("Gemini model list failed:", e)
        candidates = ["gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-3.6-flash"]

    for mid in candidates[:6]:
        try:
            res = _post_json(
                f"https://generativelanguage.googleapis.com/v1beta/models/{mid}:generateContent?key={key}",
                {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": temperature,
                        "maxOutputTokens": max_tokens,
                    },
                },
                timeout=70,
            )
            cand = (res.get("candidates") or [{}])[0]
            text = "".join(
                p.get("text", "") for p in ((cand.get("content") or {}).get("parts") or [])
            )
            finish = (cand.get("finishReason") or "").upper()
            if text.strip() and finish != "MAX_TOKENS":
                attempts.append(("Gemini", "성공"))
                return text, f"Gemini {mid} (무료 티어)"
            err = "출력 잘림(MAX_TOKENS)" if finish == "MAX_TOKENS" else "빈 응답"
            print(f"Gemini {mid}: {err}")
        except Exception as e:
            err = f"{type(e).__name__} {_code(e)}"
            print(f"Gemini {mid} failed:", e)

    attempts.append(("Gemini", err or "실패"))
    return None, None


# 채팅이 아닌 모델(음성인식·TTS·분류기 가드레일·아랍어 전용 allam)은 후보에서 뺀다.
GROQ_NON_CHAT_MARKERS = ("guard", "whisper", "tts", "allam", "safeguard")
# 실제 채팅에 강한 모델을 앞으로. 목록에 없는 모델명은 뒤로 밀린다.
GROQ_CHAT_PRIORITY = (
    "llama-3.3-70b",
    "llama-3.1",
    "gpt-oss",
    "qwen",
    "kimi",
    "deepseek",
)


def _groq_chat_models(models):
    """모델 목록에서 채팅 모델만 골라 우선순위대로 정렬한다."""
    names = []
    for m in models or []:
        name = str(m.get("id") or "").strip()
        if not name:
            continue
        low = name.lower()
        if any(mk in low for mk in GROQ_NON_CHAT_MARKERS):
            continue
        names.append(name)

    def rank(n):
        low = n.lower()
        for i, marker in enumerate(GROQ_CHAT_PRIORITY):
            if marker in low:
                return i
        return len(GROQ_CHAT_PRIORITY)

    names.sort(key=lambda n: (rank(n), n))
    return names


# ── 2. Groq ──────────────────────────────────────────────────────────────────
def _try_groq(prompt, max_tokens, temperature, attempts):
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        attempts.append(("Groq", "키 없음(건너뜀)"))
        return None, None

    err = ""
    try:
        data = _get_json(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {key}"},
        )
        models = _groq_chat_models(data.get("data") or [])
        for mid in models[:5]:
            try:
                res = _post_json(
                    "https://api.groq.com/openai/v1/chat/completions",
                    {
                        "model": mid,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                    },
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=70,
                )
                text = ((res.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                finish = ((res.get("choices") or [{}])[0].get("finish_reason") or "").lower()
                if text.strip() and finish != "length":
                    attempts.append(("Groq", "성공"))
                    return text, f"Groq {mid} (무료 티어)"
                err = "출력 잘림(length)" if finish == "length" else "빈 응답"
                print(f"Groq {mid}: {err}")
            except Exception as e:
                err = f"{type(e).__name__} {_code(e)}"
                print(f"Groq {mid} failed:", e)
    except Exception as e:
        err = f"{type(e).__name__} {_code(e)}"
        print("Groq failed:", e)

    attempts.append(("Groq", err or "실패"))
    return None, None


# ── 3. OpenRouter (:free 모델만) ─────────────────────────────────────────────
def _try_openrouter(prompt, max_tokens, temperature, attempts):
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        attempts.append(("OpenRouter", "키 없음(건너뜀)"))
        return None, None

    err = ""
    try:
        data = _get_json(OR_MODELS_URL, headers={"Authorization": f"Bearer {key}"})
        models = data.get("data", [])
        free = [
            m
            for m in models
            if m.get("id", "").endswith(":free")
            and "text" in ((m.get("architecture") or {}).get("output_modalities") or ["text"])
        ]
        if not free:
            # :free 표기가 없어진 경우 — 가격이 0인 모델로 대체
            free = [
                m
                for m in models
                if str((m.get("pricing") or {}).get("prompt")) in ("0", "0.0")
                and str((m.get("pricing") or {}).get("completion")) in ("0", "0.0")
            ]
        free.sort(
            key=lambda m: (
                0
                if any(k in m["id"] for k in ("gpt-oss", "llama", "qwen", "gemma", "mistral"))
                else 1,
                -(m.get("context_length") or 0),
                m["id"],
            )
        )
        err = "무료 모델 없음"
        for m in free[:3]:
            try:
                res = _post_json(
                    OR_CHAT_URL,
                    {
                        "model": m["id"],
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                    },
                    headers={
                        "Authorization": f"Bearer {key}",
                        "HTTP-Referer": f"https://github.com/{REPO_SLUG}",
                        "X-Title": f"{REPO_SLUG} free worker",
                    },
                    timeout=70,
                )
                choice = (res.get("choices") or [{}])[0]
                text = (choice.get("message") or {}).get("content") or ""
                if text.strip() and (choice.get("finish_reason") or "") != "length":
                    attempts.append(("OpenRouter", "성공"))
                    return text, f"OpenRouter {m['id']} (무료 모델)"
                err = "출력 잘림(length)" if choice.get("finish_reason") == "length" else "빈 응답"
                print(f"OpenRouter {m['id']}: {err}")
            except Exception as e:
                if _code(e) in (402, 429):
                    err = f"한도 초과 HTTP {_code(e)}"
                    print(f"OpenRouter {m['id']} quota:", e)
                    break
                err = f"{type(e).__name__} {_code(e)}"
                print(f"OpenRouter {m['id']} failed:", e)
    except Exception as e:
        err = f"{type(e).__name__} {_code(e)}"
        print("OpenRouter failed:", e)

    attempts.append(("OpenRouter", err or "실패"))
    return None, None


# ── 4. Cloudflare Workers AI ─────────────────────────────────────────────────
def _try_cloudflare(prompt, max_tokens, temperature, attempts):
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    acct = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    if not (token and acct):
        attempts.append(("Cloudflare", "키 없음(건너뜀)"))
        return None, None

    err = ""
    for mid in CF_MODELS:
        try:
            res = _post_json(
                CF_RUN_URL.format(acct=acct, model=mid),
                {
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
                headers={"Authorization": f"Bearer {token}"},
                timeout=70,
            )
            result = res.get("result")
            text = result.get("response") if isinstance(result, dict) else result
            text = text.strip() if isinstance(text, str) else ""
            if text:
                attempts.append(("Cloudflare", "성공"))
                return text, f"Cloudflare Workers AI {mid} (무료 1만 뉴런/일)"
            err = "빈 응답"
            print(f"Cloudflare {mid} empty answer:", res.get("errors"))
        except Exception as e:
            err = f"{type(e).__name__} {_code(e)}"
            print(f"Cloudflare {mid} failed:", e)

    attempts.append(("Cloudflare", err or "실패"))
    return None, None


# ── 5. Pollinations (키 불필요) ──────────────────────────────────────────────
POLLINATIONS_URL = "https://text.pollinations.ai/openai"


def _try_pollinations(prompt, max_tokens, temperature, attempts):
    payload = {
        "model": "openai-fast",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    for attempt in range(2):
        try:
            res = _post_json(POLLINATIONS_URL, payload, timeout=90)
            text = ((res.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if text.strip():
                attempts.append(("Pollinations", "성공" + ("(한도 대기 후)" if attempt else "")))
                return text, "Pollinations openai-fast (키 불필요·익명 무료)"
            attempts.append(("Pollinations", "빈 응답"))
            return None, None
        except urllib.error.HTTPError as e:
            # 익명 무료 티어는 IP당 45초에 1회 — 한 번만 기다렸다 재시도한다
            if e.code == 402 and attempt == 0:
                try:
                    wait = int(e.headers.get("Retry-After") or 0)
                except Exception:
                    wait = 0
                wait = min(max(wait, 5), 50)
                print(f"Pollinations 무료 한도(45초당 1회) — {wait}초 뒤 1회 재시도")
                time.sleep(wait)
                continue
            attempts.append(("Pollinations", f"HTTP {e.code}" + (" (무료 한도)" if e.code == 402 else "")))
            print("Pollinations failed:", e)
            return None, None
        except Exception as e:
            print("Pollinations failed:", e)
            attempts.append(("Pollinations", f"{type(e).__name__} {_code(e)}"))
            return None, None
    return None, None


STEP_NAMES = ("Gemini", "Groq", "OpenRouter", "Cloudflare", "Pollinations")


def attempts_line(attempts):
    """이슈 댓글에 붙일 한 줄 요약."""
    return ", ".join(f"{k}={v}" for k, v in attempts)


def ask(prompt, max_tokens=4000, temperature=0.2, skip=()):
    """무료 AI 체인을 순서대로 시도하고 (answer, used, attempts)를 돌려준다.

    skip: 건너뛸 제공자 이름 목록 (예: 출력이 잘린 제공자를 다음 호출에서 제외)
    answer가 None이면 전부 실패한 것이다.
    """
    attempts = []
    steps = {
        "Gemini": _try_gemini,
        "Groq": _try_groq,
        "OpenRouter": _try_openrouter,
        "Cloudflare": _try_cloudflare,
        "Pollinations": _try_pollinations,
    }
    for name in STEP_NAMES:
        if name in skip:
            attempts.append((name, "건너뜀(이전 호출에서 출력 잘림)"))
            continue
        text, used = steps[name](prompt, max_tokens, temperature, attempts)
        if text:
            return text, used, attempts
    return None, None, attempts
