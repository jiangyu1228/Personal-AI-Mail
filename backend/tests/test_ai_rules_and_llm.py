import uuid

from app.ai.rules.matcher import (
    RuleCandidate,
    evaluate_filter_rules,
    extract_sender_domain,
    extract_sender_email,
)
from app.core.config import Settings
from app.shared.constants import (
    AI_ANALYSIS_STATUSES,
    AI_CATEGORIES,
    AI_RULE_TYPES,
    DEFAULT_AI_FILTER_RULES,
)


def test_ai_settings_and_constants_defaults():
    """验证 M2 LLM 配置默认值与 AI 常量定义完整。"""
    settings = Settings(_env_file=None)
    assert settings.llm_base_url == "https://api.openai.com/v1"
    assert settings.llm_api_key == ""
    assert settings.llm_model == "gpt-4o-mini"
    assert settings.llm_timeout_seconds == 30.0
    assert settings.llm_max_input_chars == 8000
    assert settings.ai_auto_analyze_after_sync is True

    assert AI_CATEGORIES == ("工作", "通知", "账单", "订阅推广", "安全验证", "其他")
    assert AI_RULE_TYPES == (
        "sender_blacklist",
        "domain_blacklist",
        "keyword_block",
    )
    assert AI_ANALYSIS_STATUSES == (
        "pending",
        "completed",
        "blocked_by_rule",
        "failed",
    )
    default_patterns = {item["pattern"] for item in DEFAULT_AI_FILTER_RULES}
    assert {"验证码", "动态密码", "工资单", "机密"}.issubset(default_patterns)


def test_extract_sender_email_and_domain_with_display_name():
    """带显示名的发件人应准确解析邮箱与域名。"""
    sender = "招商银行账单 <Bill@Mail.CMBChina.com>"
    assert extract_sender_email(sender) == "bill@mail.cmbchina.com"
    assert extract_sender_domain(sender) == "mail.cmbchina.com"


def test_filter_rules_handles_comma_in_display_name():
    """Critical 回归：展示名含英文逗号（如 'Amazon.com, Inc. <a@amazon.com>'）不得绕过黑名单。"""
    sender_rule_id = uuid.uuid4()
    domain_rule_id = uuid.uuid4()
    sender_header = "Amazon.com, Inc. <auto-confirm@amazon.com>"
    assert extract_sender_email(sender_header) == "auto-confirm@amazon.com"
    assert extract_sender_domain(sender_header) == "amazon.com"

    res_sender = evaluate_filter_rules(
        sender=sender_header,
        subject="Order Confirmed",
        body_text="Your order has shipped.",
        rules=[
            RuleCandidate(
                id=sender_rule_id,
                rule_type="sender_blacklist",
                pattern="auto-confirm@amazon.com",
                is_enabled=True,
            )
        ],
    )
    assert res_sender.blocked is True
    assert res_sender.rule_id == sender_rule_id

    res_domain = evaluate_filter_rules(
        sender="Bank, China <bill@mail.cmbchina.com>",
        subject="对账单",
        body_text="明细",
        rules=[
            RuleCandidate(
                id=domain_rule_id,
                rule_type="domain_blacklist",
                pattern="cmbchina.com",
                is_enabled=True,
            )
        ],
    )
    assert res_domain.blocked is True
    assert res_domain.rule_id == domain_rule_id


def test_filter_rules_domain_matches_subdomain_and_exact():
    """domain_blacklist 应同时命中主域名与子域名，且忽略大小写和前导符号。"""
    rule_id = uuid.uuid4()
    rules = [
        RuleCandidate(
            id=rule_id,
            rule_type="domain_blacklist",
            pattern="@CMBChina.com",
            is_enabled=True,
            description="银行账单域",
        )
    ]
    res = evaluate_filter_rules(
        sender="招商银行 <bill@mail.cmbchina.com>",
        subject="本月对账单",
        body_text="请查收账单",
        rules=rules,
    )
    assert res.blocked is True
    assert res.rule_id == rule_id
    assert res.rule_type == "domain_blacklist"

    # 不相关后缀域名不得误拦截
    res_other = evaluate_filter_rules(
        sender="news@fakecmbchina.com",
        subject="广告",
        body_text="推广内容",
        rules=rules,
    )
    assert res_other.blocked is False


def test_filter_rules_sender_keyword_and_disabled_rules():
    """验证发件人黑名单、主题/正文关键词拦截以及禁用规则不生效。"""
    disabled_id = uuid.uuid4()
    sender_id = uuid.uuid4()
    kw_id = uuid.uuid4()
    rules = [
        RuleCandidate(
            id=disabled_id,
            rule_type="keyword_block",
            pattern="会议",
            is_enabled=False,
            description="禁用规则",
        ),
        RuleCandidate(
            id=sender_id,
            rule_type="sender_blacklist",
            pattern="hr@company.com",
            is_enabled=True,
            description="HR发件人",
        ),
        RuleCandidate(
            id=kw_id,
            rule_type="keyword_block",
            pattern="验证码",
            is_enabled=True,
            description="验证码拦截",
        ),
    ]

    # 禁用规则不应拦截
    assert (
        evaluate_filter_rules(
            sender="colleague@example.com",
            subject="周会会议纪要",
            body_text="本周同步事项",
            rules=rules,
        ).blocked
        is False
    )

    # 发件人命中
    res_sender = evaluate_filter_rules(
        sender="公司人事 <HR@Company.com>",
        subject="入职资料",
        body_text="请填写信息",
        rules=rules,
    )
    assert res_sender.blocked is True
    assert res_sender.rule_id == sender_id

    # 正文关键词命中
    res_kw = evaluate_filter_rules(
        sender="noreply@service.io",
        subject="登录提醒",
        body_text="您的登录验证码为 123456，5分钟内有效。",
        rules=rules,
    )
    assert res_kw.blocked is True
    assert res_kw.rule_id == kw_id


def test_parse_llm_analysis_json_handles_fenced_unknown_category_and_items():
    """验证模型输出解析：支持代码块包裹、未知分类降级、待办项归一化与非法输出报错。"""
    import pytest

    from app.ai.llm.client import parse_llm_analysis_json
    from app.core.exceptions import ExternalServiceError

    fenced = """```json
    {
      "category": "未知分类",
      "summary": "  请于本周五前提交季度项目汇报材料。  ",
      "action_items": [
        "提交季度汇报 PPT",
        {"title": "确认参会人员名单", "due_hint": "周五 18:00"},
        {"title": "   "}
      ]
    }
    ```"""
    parsed = parse_llm_analysis_json(fenced, model_name="deepseek-chat")
    assert parsed.category == "其他"
    assert parsed.summary == "请于本周五前提交季度项目汇报材料。"
    assert parsed.model_name == "deepseek-chat"
    assert parsed.action_items == [
        {"title": "提交季度汇报 PPT", "due_hint": None},
        {"title": "确认参会人员名单", "due_hint": "周五 18:00"},
    ]

    with pytest.raises(ExternalServiceError) as exc_info:
        parse_llm_analysis_json("not valid json at all", model_name="gpt-4o-mini")
    assert exc_info.value.code == "llm_invalid_output"


def test_openai_compatible_llm_client_success_and_error_handling():
    """使用 httpx.MockTransport 验证 OpenAI 兼容客户端正常解析与 HTTP/超时异常映射。"""
    import json
    import httpx
    import pytest

    from app.ai.llm.client import OpenAICompatibleLLMClient
    from app.core.exceptions import ExternalServiceError

    captured_requests: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={
                "model": "qwen-plus",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "category": "工作",
                                    "summary": "产品评审定于周四下午三点举行。",
                                    "action_items": [
                                        {"title": "准备评审文档", "due_hint": "周四 15:00"}
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )

    client = OpenAICompatibleLLMClient(
        base_url="https://llm.example.com/v1",
        api_key="sk-test-secret",
        model="qwen-plus",
        timeout_seconds=10.0,
        transport=httpx.MockTransport(ok_handler),
    )
    res = client.analyze_email(
        sender="pm@company.com",
        subject="产品评审邀请",
        received_at_iso="2026-11-26T08:00:00+00:00",
        body_text="各位好，周四下午三点召开产品评审，请提前准备文档。",
    )
    assert res.category == "工作"
    assert res.summary == "产品评审定于周四下午三点举行。"
    assert res.action_items == [{"title": "准备评审文档", "due_hint": "周四 15:00"}]
    assert res.model_name == "qwen-plus"
    assert len(captured_requests) == 1
    assert captured_requests[0].url == httpx.URL(
        "https://llm.example.com/v1/chat/completions"
    )
    assert captured_requests[0].headers["Authorization"] == "Bearer sk-test-secret"

    # 模拟 502 错误
    err_client = OpenAICompatibleLLMClient(
        base_url="https://llm.example.com/v1",
        api_key="sk-test-secret",
        model="qwen-plus",
        timeout_seconds=5.0,
        transport=httpx.MockTransport(lambda req: httpx.Response(502, text="Bad Gateway")),
    )
    with pytest.raises(ExternalServiceError) as exc_info:
        err_client.analyze_email(
            sender="a@b.com",
            subject="测试",
            received_at_iso="2026-11-26T08:00:00+00:00",
            body_text="正文",
        )
    assert exc_info.value.code == "llm_http_error"


