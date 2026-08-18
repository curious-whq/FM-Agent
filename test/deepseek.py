import os

import requests


DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY") or os.getenv("LLM_API_KEY")
if not DEEPSEEK_API_KEY:
    raise RuntimeError("请先设置 DEEPSEEK_API_KEY 或 LLM_API_KEY")

base_url = os.getenv("LLM_API_BASE_URL", "https://api.deepseek.com").rstrip("/")
url = f"{base_url}/chat/completions"

headers = {
    "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    "Content-Type": "application/json",
}

payload = {
    "model": os.getenv("LLM_MODEL", "deepseek-v4-pro"),
    "messages": [
        {"role": "user", "content": "Say hello from DeepSeek in one short sentence."},
    ],
}

resp = requests.post(url, headers=headers, json=payload, timeout=60)
print("status:", resp.status_code)
print(resp.text)
