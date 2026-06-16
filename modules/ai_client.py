"""
AI Client — wraps Groq (free+fast), Gemini (free), Claude (paid).
Set AI_PROVIDER=groq / gemini / claude in .env

All public functions accept an optional `user_keys` dict (from auth.user_keys.get_user_keys).
When provided, user-supplied API keys take priority over .env values.
"""

import logging
import config

logger = logging.getLogger(__name__)


def _resolve_keys(user_keys: dict | None) -> dict:
    """Return effective keys: user-supplied first, .env fallback."""
    if user_keys:
        return user_keys
    return {
        "groq_api_key":        config.GROQ_API_KEY,
        "gemini_api_key":      config.GEMINI_API_KEY,
        "openrouter_api_key":  config.OPENROUTER_API_KEY,
        "ai_provider":         config.AI_PROVIDER,
    }


def generate(prompt: str, max_tokens: int = 2000, user_keys: dict | None = None) -> str:
    """Send a prompt, auto-falling back across providers on rate-limit or error."""
    keys    = _resolve_keys(user_keys)
    primary = keys.get("ai_provider", config.AI_PROVIDER)

    # Build provider order: primary first, then free fallbacks
    order = [primary] + [p for p in ("groq", "gemini", "openrouter") if p != primary]

    last_err = None
    for provider in order:
        try:
            if provider == "claude":
                return _claude(prompt, max_tokens)
            elif provider == "gemini":
                return _gemini(prompt, max_tokens, api_key=keys.get("gemini_api_key"))
            elif provider == "openrouter":
                return _openrouter(prompt, max_tokens, api_key=keys.get("openrouter_api_key"))
            else:
                return _groq(prompt, max_tokens, api_key=keys.get("groq_api_key"))
        except Exception as e:
            err = str(e)
            logger.warning("Provider '%s' failed: %s", provider, err[:300])
            if "429" in err or "rate_limit" in err.lower() or "quota" in err.lower() or "401" in err or "invalid_api_key" in err.lower():
                last_err = e
                continue
            raise  # non-rate-limit error — don't swallow it

    raise RuntimeError(f"All AI providers rate-limited. Last error: {last_err}")


def _gemini(prompt: str, max_tokens: int, api_key: str | None = None) -> str:
    import time
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key or config.GEMINI_API_KEY)
    # Try models in order — fallback if one is overloaded
    models_to_try = [config.GEMINI_MODEL, "gemini-2.0-flash", "gemini-2.5-flash-lite", "gemini-flash-latest"]

    for attempt, model in enumerate(models_to_try):
        try:
            if attempt > 0:
                logger.info("Gemini fallback: trying %s", model)
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    max_output_tokens=max_tokens,
                    temperature=0.4
                )
            )
            return response.text.strip()
        except Exception as e:
            err = str(e)
            if "503" in err or "UNAVAILABLE" in err or "high demand" in err:
                wait = 5 * (attempt + 1)
                logger.warning("Gemini %s unavailable, waiting %ds before retry...", model, wait)
                time.sleep(wait)
                continue
            raise   # non-503 error — raise immediately

    raise RuntimeError("All Gemini models unavailable. Try again in a few minutes.")


def _groq(prompt: str, max_tokens: int, api_key: str | None = None) -> str:
    from groq import Groq
    client = Groq(api_key=api_key or config.GROQ_API_KEY)
    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        temperature=0.4,
    )
    return response.choices[0].message.content.strip()


def generate_with_system(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 3500,
    provider: str = "groq",
    user_keys: dict | None = None,
) -> str:
    """Send a prompt with a separate system prompt. Falls back across free providers on rate-limit."""
    keys      = _resolve_keys(user_keys)
    providers = [provider] + [p for p in ("groq", "gemini", "openrouter") if p != provider]
    last_err  = None
    for prov in providers:
        try:
            if prov == "gemini":
                return _gemini_with_system(
                    system_prompt, user_prompt, max_tokens,
                    api_key=keys.get("gemini_api_key"),
                )
            elif prov == "openrouter":
                return _openrouter_with_system(
                    system_prompt, user_prompt, max_tokens,
                    api_key=keys.get("openrouter_api_key"),
                )
            else:
                return _groq_with_system(
                    system_prompt, user_prompt, max_tokens,
                    api_key=keys.get("groq_api_key"),
                )
        except Exception as e:
            err = str(e)
            logger.warning("Provider '%s' failed: %s", prov, err[:300])
            if "429" in err or "rate_limit" in err.lower() or "quota" in err.lower() or "401" in err or "invalid_api_key" in err.lower():
                last_err = e
                continue
            raise
    raise RuntimeError(f"All providers rate-limited. Last error: {last_err}")


def generate_gemini(prompt: str, max_tokens: int = 1000, user_keys: dict | None = None) -> str:
    """Direct Gemini call — bypasses fallback chain. Use for unbiased scoring."""
    keys = _resolve_keys(user_keys)
    return _gemini(prompt, max_tokens, api_key=keys.get("gemini_api_key"))


def _groq_with_system(system_prompt: str, user_prompt: str, max_tokens: int, api_key: str | None = None) -> str:
    from groq import Groq
    client = Groq(api_key=api_key or config.GROQ_API_KEY)
    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_prompt},
        ],
        max_tokens=max_tokens,
        temperature=0.2,
    )
    return response.choices[0].message.content.strip()


def _gemini_with_system(system_prompt: str, user_prompt: str, max_tokens: int, api_key: str | None = None) -> str:
    import time
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key or config.GEMINI_API_KEY)
    models_to_try = [config.GEMINI_MODEL, "gemini-2.0-flash", "gemini-2.5-flash-lite"]

    for attempt, model in enumerate(models_to_try):
        try:
            if attempt > 0:
                logger.info("Gemini fallback: trying %s", model)
            response = client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    max_output_tokens=max_tokens,
                    temperature=0.2,
                )
            )
            return response.text.strip()
        except Exception as e:
            err = str(e)
            if "503" in err or "UNAVAILABLE" in err or "high demand" in err:
                wait = 5 * (attempt + 1)
                logger.warning("Gemini %s unavailable, waiting %ds...", model, wait)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("All Gemini models unavailable.")


def _claude(prompt: str, max_tokens: int) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    message = client.messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}]
    )
    return message.content[0].text.strip()


def _openrouter(prompt: str, max_tokens: int, api_key: str | None = None) -> str:
    from openai import OpenAI
    key = api_key or config.OPENROUTER_API_KEY
    if not key:
        raise RuntimeError("No OpenRouter API key configured")
    client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=key)
    response = client.chat.completions.create(
        model=config.OPENROUTER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        temperature=0.4,
    )
    return response.choices[0].message.content.strip()


def _openrouter_with_system(system_prompt: str, user_prompt: str, max_tokens: int, api_key: str | None = None) -> str:
    from openai import OpenAI
    key = api_key or config.OPENROUTER_API_KEY
    if not key:
        raise RuntimeError("No OpenRouter API key configured")
    client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=key)
    response = client.chat.completions.create(
        model=config.OPENROUTER_MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_prompt},
        ],
        max_tokens=max_tokens,
        temperature=0.2,
    )
    return response.choices[0].message.content.strip()
