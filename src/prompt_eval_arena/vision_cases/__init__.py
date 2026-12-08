"""单张图片题的保存校验、模型能力判断和真实请求内容。"""

import base64
import binascii
from typing import Any

MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp"}
_KNOWN_VISUAL_MODELS = {
    "gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-4.1-nano",
    "gpt-4-turbo", "gpt-4-vision-preview", "gpt-5", "gpt-5-mini", "gpt-5-nano",
    "gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-6-astra", "gpt-6-luna", "gpt-6-sol",
    "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6.2-astra", "gpt-6.2-sol",
    "llama3.2-vision", "llava", "minicpm-v", "moondream", "qwen2-vl", "qwen2.5-vl",
    "qwen3-vl", "phi-3.5-vision",
}


def validate_image(image: dict[str, Any] | None) -> None:
    """校验 JSONL 和浏览器共同使用的内联图片格式。"""
    if image is None:
        return
    if not isinstance(image, dict):
        raise ValueError("每道题只能添加一张图片")
    if not isinstance(image.get("name"), str) or not image["name"].strip():
        raise ValueError("图片需要文件名")
    mime_type = image.get("mime_type")
    if mime_type not in IMAGE_MIME_TYPES:
        raise ValueError("图片仅支持 PNG、JPEG 和 WebP 格式")
    data_url = image.get("data_url")
    prefix = f"data:{mime_type};base64,"
    if not isinstance(data_url, str) or not data_url.startswith(prefix):
        raise ValueError("图片内容必须是与文件类型一致的 Base64 数据")
    encoded = data_url[len(prefix):]
    if len(encoded) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
        raise ValueError("图片大小不能超过 8 MiB")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("图片的 Base64 内容无效") from None
    if not content or len(content) > MAX_IMAGE_BYTES:
        raise ValueError("请选择非空且不超过 8 MiB 的图片")
    valid_signature = {
        "image/png": content.startswith(b"\x89PNG\r\n\x1a\n") and content[12:16] == b"IHDR"
        and content.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"),
        "image/jpeg": content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"),
        "image/webp": content.startswith(b"RIFF") and content[8:12] == b"WEBP"
        and content[12:16] in {b"VP8 ", b"VP8L", b"VP8X"},
    }
    if not valid_signature[mime_type]:
        raise ValueError("图片内容与所选格式不符，或文件不完整")


def resolve_vision_models(provider_config: dict[str, Any]) -> list[str]:
    """供浏览器使用的视觉模型精确白名单。"""
    configured = provider_config.get("vision_models")
    if configured is not None:
        if not isinstance(configured, list) or any(not isinstance(item, str) for item in configured):
            raise ValueError("provider.vision_models 必须是支持图片的模型名称列表")
        return list(dict.fromkeys(configured))
    listed_models = provider_config.get("models")
    if isinstance(listed_models, list):
        visual_models = [item for item in listed_models if isinstance(item, str) and item.lower().rsplit("/", 1)[-1] in _KNOWN_VISUAL_MODELS]
    else:
        visual_models = sorted(_KNOWN_VISUAL_MODELS)
    configured_model = provider_config.get("model")
    if provider_config.get("supports_vision") is True and isinstance(configured_model, str):
        visual_models.append(configured_model)
    if provider_config.get("supports_vision") is False and isinstance(configured_model, str):
        visual_models = [model for model in visual_models if model != configured_model]
    return list(dict.fromkeys(visual_models))


def supports_vision(provider_config: dict[str, Any], model: str | None = None) -> bool:
    """显式名单优先，其他配置识别已知视觉模型名称。"""
    selected = model or str(provider_config.get("model", ""))
    configured = provider_config.get("vision_models")
    if configured is not None:
        if not isinstance(configured, list) or any(not isinstance(item, str) for item in configured):
            raise ValueError("provider.vision_models 必须是支持图片的模型名称列表")
        return selected in configured
    if selected == provider_config.get("model") and isinstance(provider_config.get("supports_vision"), bool):
        return provider_config["supports_vision"]
    name = selected.lower().rsplit("/", 1)[-1]
    return name in _KNOWN_VISUAL_MODELS


def user_message(prompt: str, image: dict[str, Any] | None, provider_kind: str) -> dict[str, Any]:
    """把问题和原始图片一起放入服务支持的用户消息。"""
    if image is None:
        return {"role": "user", "content": prompt}
    if provider_kind == "ollama":
        return {"role": "user", "content": prompt, "images": [image["data_url"].split(",", 1)[1]]}
    return {"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": image["data_url"]}},
    ]}
