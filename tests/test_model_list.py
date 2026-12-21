"""模型列表解析：兼容 OpenAI 标准与常见网关返回结构。"""

from app.core.llm import _model_capability_hints, _model_ids


def test_model_ids_openai_data_list():
    payload = {
        "object": "list",
        "data": [
            {"id": "LongCat-2.5", "object": "model"},
            {"id": "LongCat-2.5-Thinking", "object": "model"},
            {"id": "LongCat-2.5", "object": "model"},
        ],
    }
    assert _model_ids(payload) == ["LongCat-2.5", "LongCat-2.5-Thinking"]


def test_model_ids_gateway_variants():
    assert _model_ids({"models": ["b", "A"]}) == ["A", "b"]
    assert _model_ids([{"name": "deepseek-chat"}, {"model": "qwen-max"}]) == [
        "deepseek-chat",
        "qwen-max",
    ]
    assert _model_ids([{"id": "  "}, None]) == []
    assert _model_ids("unexpected") == []


def test_model_capability_hints_from_provider_metadata():
    payload = {
        "data": [
            {
                "id": "vendor/omni-vision",
                "architecture": {
                    "modality": "text+image->text",
                    "input_modalities": ["text", "image"],
                },
            },
            {
                "id": "vendor/video-model",
                "modalities": {"input": ["text", "video"]},
            },
            {
                "id": "vendor/plain-chat",
                "capabilities": {"vision": False},
            },
            {
                "id": "reference-only",
                "description": "this text mentions vision and video but should be ignored",
            },
            {"id": "string-model"},
        ]
    }
    hints = _model_capability_hints(payload)
    assert hints["vendor/omni-vision"] == ["text", "vision"]
    assert hints["vendor/video-model"] == ["text", "vision", "video"]
    # 没有能力元数据的模型不返回提示，交由前端按模型名规则兜底
    assert "vendor/plain-chat" not in hints
    assert "reference-only" not in hints
    assert "string-model" not in hints
