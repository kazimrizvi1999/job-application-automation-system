"""
AI Client — wraps Groq (free+fast), Gemini (free), Claude (paid).
Set AI_PROVIDER=groq / gemini / claude in .env
"""

import logging
import config

logger = logging.getLogger(__name__)


def generate(prompt: str, max_tokens: int = 2000) -> str:
    """Send a prompt and return the text response."""
    if config.AI_PROVIDER == "claude":
        return _claude(prompt, max_tokens)
    elif config.AI_PROVIDER == "gemini":
        return _gemini(prompt, max_tokens)
    else:
        return _groq(prompt, max_tokens)


def _gemini(prompt: str, max_tokens: int) -> str:
    import time
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=config.GEMINI_API_KEY)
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


def _groq(prompt: str, max_tokens: int) -> str:
    from groq import Groq
    client = Groq(api_key=config.GROQ_API_KEY)
    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        temperature=0.4,
    )
    return response.choices[0].message.content.strip()


def _claude(prompt: str, max_tokens: int) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    message = client.messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}]
    )
    return message.content[0].text.strip()
