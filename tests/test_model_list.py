"""模型列表解析：兼容 OpenAI 标准与常见网关返回结构。"""

from app.core.llm import _model_ids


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
