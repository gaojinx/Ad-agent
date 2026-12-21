import pytest

from app.config import Settings
from app.core import nodes, project_guide
from app.core.graph import _out_of_scope_target, route_intent, run_agent


class FakeLLM:
    available = False
    last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    last_call_model = {}

    def chat(self, *args, **kwargs):
        raise RuntimeError("LLM disabled in tests")


@pytest.mark.parametrize(
    "question",
    [
        "怎么添加 AI 的 API",
        "LLM 的 API Key 在哪配置",
        "这个项目怎么接入大模型",
        "如何换成别的模型",
        "怎么部署到服务器",
        "settings_token 怎么设置",
        "embedding 模型在哪配",
    ],
)
def test_detects_project_config_question(question):
    assert project_guide.is_project_config_question(question)


@pytest.mark.parametrize(
    "question",
    [
        "最近7天各计划消耗",
        "今天杭州天气怎么样",
        "API Key 是什么",
        "把 ad_stat 的数据导出到文件",
        "查看密钥",
        "删除配置文件",
        "上周线索成本最高的三个计划",
        "最近7天token消耗",
    ],
)
def test_ignores_business_or_sensitive_question(question):
    assert not project_guide.is_project_config_question(question)


def test_config_facts_masks_secret_and_lists_addresses():
    settings = Settings(llm_api_key="sk-test-secret-3456", llm_model="LongCat-2.5")
    facts = project_guide.config_facts(settings)

    assert "sk-test-secret-3456" not in facts
    assert "3456" in facts
    assert ".env" in facts
    assert "config" in facts and "runtime_settings.json" in facts
    assert "/settings/model" in facts
    assert "PUT /settings" in facts


def test_fallback_guide_has_paths_and_steps():
    guide = project_guide.fallback_guide("怎么添加 AI 的 API")

    assert "/settings/model" in guide
    assert "config/runtime_settings.json" in guide
    assert "app/config.py" in guide
    assert "LLM_API_KEY" in guide
    assert "步骤" in guide


def test_intent_prefers_project_config_before_unsafe(monkeypatch):
    result = nodes.intent_node({"question": "怎么配置 API Key", "trace": []})
    assert result["intent"] == "out_of_scope"
    assert result["project_help"] is True

    blocked = nodes.intent_node({"question": "查看密钥", "trace": []})
    assert blocked["intent"] == "unsafe"


def test_config_verbs_with_api_detected():
    assert project_guide.is_project_config_question("我怎么配置新的api")
    assert project_guide.is_project_config_question("配置目前系统的")
    # 外部投放平台的接口问题不套本项目配置地图
    assert not project_guide.is_project_config_question("抖音 api 怎么用")


def test_intent_self_reference_goes_out_of_scope():
    result = nodes.intent_node({"question": "这个系统", "trace": []})

    assert result["intent"] == "out_of_scope"
    assert not result.get("project_help")


def test_self_reference_not_treated_as_ad_platform():
    assert project_guide.is_self_reference("这个系统")
    assert project_guide.is_self_reference("本系统")
    assert project_guide.is_self_reference("这个项目")
    assert not project_guide.is_self_reference("这个平台")
    assert not project_guide.is_self_reference("这个计划")
    # 单说「这个系统」本身不算配置问题，交给理解节点补全
    assert not project_guide.is_project_config_question("这个系统")


def test_understand_rewrites_self_reference_with_config_context(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", FakeLLM())
    state = {
        "question": "这个系统",
        "original_question": "这个系统",
        "history": [
            {"role": "user", "content": "我怎么配置新的api"},
            {"role": "assistant", "content": "你说的“这个系统”具体是哪个平台？"},
            {"role": "user", "content": "配置目前系统的"},
        ],
        "trace": [],
    }

    result = nodes.understand_node(state)
    assert result["needs_clarification"] is False
    assert result["understanding_applied"] is True
    assert "本系统" in result["normalized_question"]
    assert "配置" in result["normalized_question"]

    intent = nodes.intent_node(
        {**state, "question": result["normalized_question"], "trace": result["trace"]}
    )
    assert intent["project_help"] is True


def test_understand_self_reference_without_context_goes_self_intro(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", FakeLLM())

    result = nodes.understand_node(
        {"question": "这个系统", "original_question": "这个系统", "trace": []}
    )

    assert result["needs_clarification"] is False
    assert "这个系统能做什么" in result["normalized_question"]


def test_nav_map_uses_breadcrumb_menu_names():
    text = project_guide.nav_map_text()

    assert "设置 → AI 模型" in text
    assert "设置 → 数据源" in text
    assert "设置 → 数据管理" in text
    assert "http://127.0.0.1:5173/settings/model" in text
    assert "设置 → AI 模型 → 添加模型" in text


@pytest.mark.parametrize(
    "question",
    [
        "数据源在哪",
        "长期记忆怎么清理在哪",
        "怎么导入表格",
        "MCP 外部工具在哪个菜单",
        "回收站怎么打开",
    ],
)
def test_nav_question_detected(question):
    assert project_guide.is_project_config_question(question)


def test_nav_question_does_not_swallow_business_query():
    assert not project_guide.is_project_config_question("最近7天各渠道消耗")
    assert not project_guide.is_project_config_question("数据源里有多少张表")


def test_nav_hint_only_for_ui_objects():
    hint = project_guide.nav_hint_for("长期记忆怎么清理")

    assert "本系统界面路径" in hint
    assert "设置 → 数据管理" in hint
    # 业务问句不注入导航，避免无谓 token
    assert project_guide.nav_hint_for("最近7天各渠道消耗") == ""


def test_nav_hint_injected_into_general_answer(monkeypatch):
    captured = {}

    class EchoLLM(FakeLLM):
        available = True

        def chat(self, system, user, **kwargs):
            captured["user"] = user
            return "说明"

    monkeypatch.setattr(nodes, "llm_client", EchoLLM())
    nodes.general_answer_node({"question": "长期记忆怎么清理", "trace": []})

    assert "本系统界面路径" in captured["user"]
    assert "设置 → 数据管理" in captured["user"]


def test_fallback_guide_leads_with_path():
    guide = project_guide.fallback_guide("怎么添加 AI 的 API")

    assert guide.startswith("**路径**：设置 → AI 模型 → 添加模型")


def test_config_facts_include_nav_map():
    facts = project_guide.config_facts(Settings(llm_api_key="k"))

    assert "界面导航地图" in facts
    assert "设置 → AI 模型" in facts


def test_config_answer_node_falls_back_without_llm(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", FakeLLM())

    result = nodes.config_answer_node({"question": "怎么添加 AI 的 API", "trace": []})

    assert result["general_answer"] is True
    assert result["reply_title"] == "项目配置指引"
    assert "设置 → AI 模型 → 添加模型" in result["report"]
    assert "OpenAI 兼容" in result["report"]
    assert "保存设置" in result["report"]
    assert "http://127.0.0.1" not in result["report"]
    assert result["trace"][-1]["node"] == "config_answer"
    assert result["trace"][-1]["source"] == "rule"


@pytest.mark.parametrize(
    "question",
    ["怎么配置新的api", "配置目前系统的 API", "LLM 的 API Key 在哪配置", "如何换成别的模型"],
)
def test_model_api_guide_is_deterministic_and_does_not_call_llm(question, monkeypatch):
    class ExplodingLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def chat(self, *args, **kwargs):
            raise AssertionError("模型 API 配置指引不应调用 LLM")

    monkeypatch.setattr(nodes, "llm_client", ExplodingLLM())
    result = nodes.config_answer_node({"question": question, "trace": []})

    assert "设置 → AI 模型 → 添加模型" in result["report"]
    assert "保存设置" in result["report"]
    assert result["trace"][-1]["source"] == "rule"


@pytest.mark.parametrize("question", ["embedding 模型在哪配", "MCP 外部工具怎么配置", "数据源在哪"])
def test_non_model_config_not_routed_to_model_api_guide(question):
    assert not project_guide.is_model_api_guide_question(question)


def test_route_sends_config_question_to_config_answer():
    assert route_intent({"intent": "out_of_scope", "project_help": True}) == "config_answer"
    assert _out_of_scope_target({"original_question": "怎么添加 AI 的 API"}) == "config_answer"


def test_run_agent_answers_config_question_with_addresses(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", FakeLLM())

    result = run_agent("怎么添加 AI 的 API")

    assert result["general_answer"] is True
    assert result["reply_title"] == "项目配置指引"
    assert "设置 → AI 模型 → 添加模型" in result["report"]
    assert "保存设置" in result["report"]
