"""外部大模型配对：OpenAI 兼容接口（DeepSeek / 通义 / 本地 vLLM 都能用）。

设计取舍：
  * 不引入 openai 包，用 urllib，保持内核零依赖。
  * 只把「确定性配对没搞定的」条目送给模型，省钱也省时间。
  * 让模型输出下标而不是文件名，避免它改写、转义、编造路径。
  * 结果按内容哈希缓存，同一批文件重复跑不再花钱。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import app_dir

SYSTEM_PROMPT = """你是一个视频与字幕文件配对助手。

用户有一批字幕文件（可能会挂在任意子目录下）和一批视频文件，需要判断每个字幕属于哪个视频。
判断依据只有文件名本身。

规则：
1. 集号可能以这些形式出现：第01話、第01集、第一集、第十二話、[01]、S01E01、EP01、- 01 -。
   中文数字要换算成阿拉伯数字：第一集=1、第十二集=12、第二十一集=21。也可能只出现在上级目录名里。
2. 集号要和视频的集号对上，不要按列表顺序猜。
3. 类型各自独立编号，不可混配：正片 / 剧场版 / OVA·OAD / SP·特典 / NCOP·NCED /
   迷你动画 / PV·预告 / CM / 菜单 / Remix / 音乐 / IV（采访）/ Drama（广播剧）。
   同一个数字在不同类型下不是同一集：`[Menu01]` 不是第 1 集，`[IV02]` 也不是。
4. 如果是迷你动画、SP、OVA、CM 这类独立编号的附属内容，只有当视频列表里确实存在
   同类型的对应集时才配对；OVA 与 SP 可以互相视作同类。
5. **同一个视频可以（也应该）对应多个不同语言的字幕**，例如同一集同时有 .tc 繁中、.sc 简中、.jpn 日文。
   只要语言不同，就都要配对出来，绝不能因为「这个视频已经被占了」而把后面的字幕丢掉。
   同一个视频配同一个语言的两份，才是冲突。
6. 判断不了就放进 unmatched，绝对不要为了凑数而编造对应关系。

只输出 JSON，不要解释，不要 markdown 代码块。格式：
{"pairs":[{"sub":1,"video":3}],"unmatched":[2,4]}
下标从 1 开始，对应下面两个列表的序号。pairs 里可以出现多条 video 相同的记录。"""

# 提示词或解析规则一改，旧缓存就不可信了。带上版本号让旧结果自动失效。
PROMPT_VERSION = "3"


class LlmError(RuntimeError):
    """调用失败，消息可直接展示给用户。"""


@dataclass
class LlmConfig:
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = ""
    timeout: int = 120
    max_items: int = 60

    @property
    def endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    @property
    def ready(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)


def _cache_dir() -> Path:
    return app_dir() / "llm_cache"


def _cache_key(cfg: LlmConfig, subs: list[str], videos: list[str]) -> str:
    raw = json.dumps(
        {"v": PROMPT_VERSION, "model": cfg.model, "subs": subs, "videos": videos},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _post(cfg: LlmConfig, payload: dict) -> dict:
    request = urllib.request.Request(
        cfg.endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=cfg.timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
            detail = body.get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001 - 错误体解析失败不掩盖原始错误
            pass
        hint = {
            401: "API Key 无效或已过期",
            402: "账户余额不足",
            429: "请求过于频繁或额度用尽",
        }.get(exc.code, f"HTTP {exc.code}")
        raise LlmError(f"{hint}：{detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise LlmError(f"网络不可达：{exc.reason}") from exc
    except TimeoutError as exc:
        raise LlmError(f"请求超时（{cfg.timeout}s），可减小批次或用 --no-llm") from exc


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise LlmError(f"模型没有返回合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise LlmError("模型返回的 JSON 不是对象")
    return data


def request_mapping(
    cfg: LlmConfig,
    subs: list[str],
    videos: list[str],
    *,
    use_cache: bool = True,
) -> tuple[dict[int, int], set[int], bool]:
    """返回 ({字幕下标: 视频下标}, {未配上的字幕下标}, 是否命中缓存)。下标均从 0 开始。"""
    key = _cache_key(cfg, subs, videos)
    cache_path = _cache_dir() / f"{key}.json"
    if use_cache and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            return (
                {int(k): int(v) for k, v in cached["pairs"].items()},
                set(cached.get("unmatched", [])),
                True,
            )
        except (OSError, ValueError, KeyError):
            pass

    sub_lines = [f"{i + 1}. {name}" for i, name in enumerate(subs)]
    video_lines = [f"{i + 1}. {name}" for i, name in enumerate(videos)]
    user_prompt = (
        "字幕文件：\n" + "\n".join(sub_lines) + "\n\n"
        "视频文件：\n" + "\n".join(video_lines)
    )

    payload = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }

    try:
        response = _post(cfg, payload)
    except LlmError as exc:
        if "response_format" not in str(exc):
            raise
        payload.pop("response_format", None)
        response = _post(cfg, payload)

    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmError(f"返回结构异常：{exc}") from exc

    data = _extract_json(content)

    pairs: dict[int, int] = {}
    per_video: dict[int, int] = {}
    for item in data.get("pairs", []):
        try:
            sub_idx = int(item["sub"]) - 1
            video_idx = int(item["video"]) - 1
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= sub_idx < len(subs)) or not (0 <= video_idx < len(videos)):
            continue  # 越界的一律丢弃，模型编造的下标不能信
        if sub_idx in pairs:
            continue  # 同一个字幕给了两个答案，只认第一个
        # 一个视频可以收多个字幕（简繁日各一份）。上限留个余量，
        # 防止模型乱配对时把几十条全压到同一个视频上；真正的同语言冲突交给上层判定。
        if per_video.get(video_idx, 0) >= 4:
            continue
        pairs[sub_idx] = video_idx
        per_video[video_idx] = per_video.get(video_idx, 0) + 1

    unmatched = {i for i in range(len(subs)) if i not in pairs}

    if use_cache:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(
                    {"pairs": pairs, "unmatched": sorted(unmatched)},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    return pairs, unmatched, False


def request_json(
    cfg: LlmConfig,
    system_prompt: str,
    user_prompt: str,
    *,
    namespace: str = "json",
    use_cache: bool = True,
) -> tuple[dict, bool]:
    """通用的一次性 JSON 对话：返回 (解析后的对象, 是否命中缓存)。

    ``namespace`` 把不同用途的缓存分开存放，换提示词时改它（或改内容）就能让
    旧缓存失效——缓存键里已经带了完整的 system / user 文本。
    """
    raw = json.dumps(
        {
            "ns": namespace,
            "model": cfg.model,
            "system": system_prompt,
            "user": user_prompt,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    key = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    cache_path = _cache_dir() / f"{namespace}-{key}.json"
    if use_cache and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            data = cached.get("data")
            if isinstance(data, dict):
                return data, True
        except (OSError, ValueError, KeyError):
            pass

    payload = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    try:
        response = _post(cfg, payload)
    except LlmError as exc:
        if "response_format" not in str(exc):
            raise
        payload.pop("response_format", None)
        response = _post(cfg, payload)

    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmError(f"返回结构异常：{exc}") from exc

    data = _extract_json(content)
    if use_cache:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"data": data}, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            pass
    return data, False


def resolve_key(stored: str = "") -> str:
    """优先读环境变量，避免把密钥写进配置文件。"""
    return os.environ.get("MINXI_LLM_API_KEY", "").strip() or stored.strip()


def test_connection(cfg: LlmConfig) -> str:
    """最小代价地验证地址、密钥、模型是否可用。成功返回说明文字，失败抛 LlmError。"""
    if not cfg.ready:
        raise LlmError("地址、模型或 API Key 有一项为空")

    payload = {
        "model": cfg.model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "temperature": 0,
    }
    started = time.monotonic()
    response = _post(cfg, payload)
    elapsed = (time.monotonic() - started) * 1000

    try:
        answered = response["choices"][0]["message"].get("content") or ""
        served = response.get("model") or cfg.model
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise LlmError(f"返回结构异常：{exc}") from exc

    detail = f"连接正常 · {served} · {elapsed:.0f} ms"
    if not answered:
        detail += "（返回内容为空，但接口已响应）"
    return detail
