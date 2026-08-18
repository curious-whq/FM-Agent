import os
import json
import requests

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
if not OPENROUTER_API_KEY:
    raise RuntimeError("请先设置 OPENROUTER_API_KEY")

url = "https://openrouter.ai/api/v1/chat/completions"

headers = {
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type": "application/json",
    "HTTP-Referer": "http://localhost",
    "X-Title": "OpenRouter DeepSeek BYOK Test",
}

data = {
    "model": "deepseek/deepseek-v4-pro",
    "messages": [
        {"role": "user", "content": "Say hello in one sentence."}
    ],
    "max_tokens": 50,
    "provider": {
        "allow_fallbacks": False,
        "data_collection": "allow"
    }
}

resp = requests.post(url, headers=headers, json=data, timeout=60)

print("Status Code:", resp.status_code)
try:
    print(json.dumps(resp.json(), indent=2, ensure_ascii=False))
except Exception:
    print(resp.text)