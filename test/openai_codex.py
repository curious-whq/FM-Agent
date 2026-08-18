import os

from openai import OpenAI


OPENAI_API_KEY = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
if not OPENAI_API_KEY:
    raise RuntimeError("请先设置 OPENAI_API_KEY 或 LLM_API_KEY")

client = OpenAI(
    api_key=OPENAI_API_KEY,
    base_url=os.getenv("LLM_API_BASE_URL", "https://api.openai.com/v1"),
)

model = os.getenv("LLM_MODEL", "gpt-5.5")
print(f"model: {model}")

resp = client.chat.completions.create(
    model=model,
    messages=[
        {"role": "user", "content": "Say hello from OpenAI Codex in one short sentence."},
    ],
)

print(resp.choices[0].message.content)
if resp.usage:
    print(resp.usage.model_dump())
