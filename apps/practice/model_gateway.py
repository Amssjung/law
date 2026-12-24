"""AI-1 本地模型边界。业务层负责授权和语义检查，网关不保存输入或回答。"""
import http.client
import ipaddress
import math
import time
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from django.conf import settings

from apps.practice.model_output import output_schema, valid_response
from apps.practice.models import ModelPurpose

PURPOSES = (
    ModelPurpose.FACT, ModelPurpose.TIMELINE, ModelPurpose.EVIDENCE,
    ModelPurpose.STRATEGY, ModelPurpose.DRAFT,
)
RETENTIONS = (ModelPurpose.SUGGESTION, ModelPurpose.METRICS)
MANUAL = "模型请求未通过本地安全检查，请改用人工录入"
MAX_RESPONSE = 1024 * 1024
# 为模板和输出留出空间。分批阅卷上线前，过大的输入交人工处理，避免整卷被静默截断。
MAX_PROMPT_BYTES = 2800
MODEL_NAME = re.compile(r"[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?")
LOCAL_URL = re.compile(r"http://(127\.0\.0\.1|localhost|\[::1\]|host\.docker\.internal):([0-9]{1,5})/?")


@dataclass(frozen=True)
class ModelRequest:
    purpose: str
    classification: str
    retention: str
    model: str
    prompt: str = field(repr=False)
    operation: str = "generate"
    digest: str = ""


@dataclass(frozen=True)
class ModelResult:
    status: str
    text: str | None = field(default=None, repr=False)
    # 本机推理不产生供应商账单。预算及用量只在内存中流转。
    input_tokens: int | None = None
    output_tokens: int | None = None
    external_cost: int = 0


class AccessChanged(Exception):
    """授权或版本变化，丢弃返回内容，仅向业务层传递固定错误。"""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.response = status, detail, None


def local_endpoint():
    match = LOCAL_URL.fullmatch(settings.OLLAMA_BASE_URL)
    if not match or not 1 <= int(match[2]) <= 65535:
        return None
    host = match[1]
    if host == "host.docker.internal":
        # 容器只使用管理员显式固定的私网宿主机地址，不向 DNS 查询目的地。
        try:
            address = ipaddress.IPv4Address(settings.OLLAMA_DOCKER_HOST_IP)
        except ValueError:
            return None
        if not any(address in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            return None
        host = str(address)
    elif host == "localhost":
        host = "127.0.0.1"
    return host.strip("[]"), int(match[2])


def local_name(name):
    return (isinstance(name, str) and len(name) <= 80 and MODEL_NAME.fullmatch(name) is not None
            and "cloud" not in name.lower())


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _safe_prompt(text):
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        return False
    try:
        return len(text.encode("utf-8")) <= MAX_PROMPT_BYTES
    except UnicodeEncodeError:
        return False


def allowed(request):
    if request.classification == "synthetic":
        # 独立评测命令可在业务后端为 fixture 时显式选择真实模型。
        if (settings.APP_ENV != "test" or settings.DATABASES["default"]["NAME"] not in {"law_eval", "test_law_eval"}
                or request.retention != ModelPurpose.METRICS or request.purpose == ModelPurpose.DRAFT):
            return False
    elif request.classification != "case" or settings.MODEL_BACKEND != "ollama":
        return False
    return (request.operation == "generate" and request.purpose in PURPOSES
            and request.retention in RETENTIONS and local_name(request.model)
            and (request.digest == "" or valid_digest(request.digest))
            and local_endpoint() is not None and _safe_prompt(request.prompt))


def _request(endpoint, path, body=None, *, timeout=2):
    # HTTPConnection 不继承系统代理，不跟随 30x，不执行工具调用。
    conn = http.client.HTTPConnection(*endpoint, timeout=timeout)
    try:
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        conn.request("POST" if data else "GET", path, data, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("local model unavailable")
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("model response too large")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("invalid envelope")
        return payload
    finally:
        conn.close()


def ollama_available():
    endpoint = local_endpoint()
    if not endpoint:
        return False
    try:
        return isinstance(_request(endpoint, "/api/tags").get("models"), list)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return False


def _has_local_weights(info):
    metadata = info.get("model_info")
    return (not info.get("remote_host") and not info.get("remote_model")
            and isinstance(metadata, dict) and type(metadata.get("general.parameter_count")) is int
            and metadata["general.parameter_count"] > 0
            and isinstance(info.get("capabilities"), list) and "completion" in info["capabilities"])


def inventory(*, generation_only=False):
    """仅读取本地服务清单。下载、转发及远程别名不属于此操作。"""
    endpoint = local_endpoint()
    if not endpoint:
        return {}
    rows = _request(endpoint, "/api/tags").get("models")
    if not isinstance(rows, list):
        return {}
    found = {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        name, digest = row.get("name"), row.get("digest")
        if (not local_name(name) or not valid_digest(digest) or ":" not in name
                or row.get("remote_host") or row.get("remote_model")):
            continue
        if name in found:
            return {}
        found[name] = digest
    if generation_only:
        return {name: value for name, value in found.items()
                if _has_local_weights(_request(endpoint, "/api/show", {"model": name}))}
    return found


def confirm_local(name, digest):
    """管理员保存前检查完整标签、权重类型和清单摘要。"""
    if not local_name(name) or not valid_digest(digest) or inventory().get(name) != digest:
        return False
    return _has_local_weights(_request(local_endpoint(), "/api/show", {"model": name}))


def _tokens(payload, key):
    value = payload.get(key)
    return value if type(value) is int and value >= 0 else None


class LocalModel:
    def __init__(self, recheck: Callable[[], None], digest=""):
        self.recheck = recheck
        self.digest = digest
        self.tokens = (None, None)

    def generate(self, prompt, model_name, *, skill):
        endpoint = local_endpoint()
        if not endpoint or not local_name(model_name):
            return None
        info = _request(endpoint, "/api/show", {"model": model_name})
        if not _has_local_weights(info) or (self.digest and inventory().get(model_name) != self.digest):
            return None
        body = {
            "model": model_name, "prompt": prompt, "stream": False, "think": False,
            "format": output_schema(skill),
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 1024},
        }
        self.recheck()
        payload = _request(endpoint, "/api/generate", body, timeout=60)
        if self.digest and (payload.get("model") != model_name or inventory().get(model_name) != self.digest):
            return None
        self.tokens = (_tokens(payload, "prompt_eval_count"), _tokens(payload, "eval_count"))
        text = payload.get("response")
        if (payload.get("done") is not True or payload.get("done_reason") != "stop"
                or payload.get("error") or payload.get("tool_calls") or not isinstance(text, str)):
            return ""
        if not valid_response(text, skill):
            return ""
        if skill == ModelPurpose.DRAFT:
            return json.loads(text)["draft"]
        return text


def invoke(request: ModelRequest, recheck: Callable[[], None]) -> ModelResult:
    """发送和交付前都重新验证。空串为无效回答，None 为不可用，均不回退到其他模型。"""
    if not allowed(request):
        return ModelResult("blocked")
    provider = LocalModel(recheck, request.digest)
    recheck()
    try:
        text = provider.generate(request.prompt, request.model, skill=request.purpose)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        text = None
    recheck()
    status = "unavailable" if text is None else ("invalid" if not text else "candidate")
    return ModelResult(status, text, *provider.tokens)


# 专用本地嵌入模型。分批前后复查授权，不接受客户端提供模型、地址或操作。
EMBED_MODEL = "qwen3-embedding:0.6b"
EMBED_DIM = 1024
EMBED_LIMIT = 128


def embed(texts, recheck):
    """单次检索的临时向量。整批失败时不交付部分向量。"""
    endpoint = local_endpoint()
    if (not endpoint or settings.MODEL_BACKEND != "ollama" or not 1 <= len(texts) <= EMBED_LIMIT + 1
            or not all(_safe_prompt(t) for t in texts)):
        return None
    vectors = []
    deadline = time.monotonic() + 60
    recheck()
    try:
        info = _request(endpoint, "/api/show", {"model": EMBED_MODEL}, timeout=5)
        meta = info.get("model_info")
        if (info.get("remote_host") or info.get("remote_model") or info.get("error")
                or not isinstance(meta, dict) or type(meta.get("general.parameter_count")) is not int
                or meta["general.parameter_count"] <= 0 or not isinstance(info.get("capabilities"), list)
                or "embedding" not in info["capabilities"]):
            return None
        for i in range(0, len(texts), 16):
            batch = texts[i:i + 16]
            recheck()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            reply = _request(endpoint, "/api/embed", {
                "model": EMBED_MODEL, "input": batch, "truncate": False,
            }, timeout=min(remaining, 30))
            recheck()
            rows = reply.get("embeddings")
            if (reply.get("error") or reply.get("model") != EMBED_MODEL
                    or not isinstance(rows, list) or len(rows) != len(batch)):
                return None
            for row in rows:
                if (not isinstance(row, list) or len(row) != EMBED_DIM
                        or not all(type(n) in (float, int) and math.isfinite(n) for n in row)):
                    return None
                norm = math.hypot(*row)
                if not math.isfinite(norm) or norm < 1e-10:
                    return None
                vectors.append([n / norm for n in row])
    except (OSError, http.client.HTTPException, ValueError, RecursionError, OverflowError):
        return None
    return vectors if time.monotonic() <= deadline else None


def evaluate(prompt, *, skill):
    request = ModelRequest(skill, "synthetic", ModelPurpose.METRICS, settings.OLLAMA_MODEL, prompt)
    return invoke(request, lambda: None).text
