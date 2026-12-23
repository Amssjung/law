"""仅向固定回环地址发送合成数据，不跟随重定向，不读代理或业务配置。"""
import http.client
import json
from time import perf_counter

MODEL = "qwen3:8b"
VECTOR = "qwen3-embedding:0.6b"
OPTIONS = dict(num_ctx=4096, temperature=0, seed=42, num_predict=180)


def api(path, data=None):
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=60)
    try:
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        conn.request("POST" if body else "GET", "/api/" + path, body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def generate(prompt, schema):
    start = perf_counter()
    data = api("generate", dict(model=MODEL, prompt=prompt, options=OPTIONS,
                                format=schema, think=False, stream=False))
    stats = dict(ms=round(1000 * (perf_counter() - start), 2),
                 tokens=data.get("prompt_eval_count"), output=data.get("eval_count"),
                 load_ms=round(data.get("load_duration", 0) / 1e6, 2))
    if data.get("done_reason") != "stop":
        raise ValueError("incomplete")
    return json.loads(data["response"]), stats
