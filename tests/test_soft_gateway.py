"""soft_gateway.py 的单元测试。"""
import pytest
from src.core.soft_gateway import SoftGateway, GatewayResult


@pytest.fixture
def gateway() -> SoftGateway:
    return SoftGateway(max_retries=2)


class TestSuccessfulParse:
    """首次解析成功的场景。"""

    def test_valid_json(self, gateway):
        def parse_fn(raw):
            import json
            return json.loads(raw)

        result = gateway.validate_and_retry(
            '{"key": "value"}',
            parse_fn,
        )
        assert result.success
        assert result.data == {"key": "value"}
        assert result.retries == 0
        assert not result.accepted_as_is


class TestRetryLogic:
    """重试逻辑测试。"""

    def test_retry_once_then_succeed(self, gateway):
        call_count = 0

        def parse_fn(raw):
            nonlocal call_count
            call_count += 1
            if call_count <= 1:
                raise ValueError("Invalid JSON")
            return {"parsed": True}

        def retry_fn(hint, retry_num):
            return '{"parsed": true}'

        result = gateway.validate_and_retry(
            'invalid json',
            parse_fn,
            retry_fn,
        )
        assert result.success
        assert result.retries == 1
        assert not result.accepted_as_is

    def test_retry_twice_then_force_accept(self, gateway):
        def parse_fn(raw):
            raise ValueError("Always fails")

        def retry_fn(hint, retry_num):
            return 'still invalid'

        result = gateway.validate_and_retry(
            'invalid',
            parse_fn,
            retry_fn,
        )
        assert result.success
        assert result.retries == 2
        assert result.accepted_as_is
        assert len(result.warnings) > 0

    def test_no_retry_fn_force_accept(self, gateway):
        def parse_fn(raw):
            raise ValueError("Always fails")

        result = gateway.validate_and_retry(
            'invalid',
            parse_fn,
            retry_fn=None,
        )
        assert result.success
        assert result.accepted_as_is


class TestCorrectionHints:
    """修正指令生成测试。"""

    def test_json_error_hint(self):
        hint = SoftGateway._build_correction_hint("Expecting JSON", 1)
        assert "JSON" in hint

    def test_missing_field_hint(self):
        hint = SoftGateway._build_correction_hint("field required: name", 1)
        assert "必填" in hint

    def test_enum_error_hint(self):
        hint = SoftGateway._build_correction_hint("value is not a valid enum", 1)
        assert "允许" in hint

    def test_last_retry_hint(self):
        hint = SoftGateway._build_correction_hint("some error", 2)
        assert "最后" in hint

    def test_generic_hint(self):
        hint = SoftGateway._build_correction_hint("unknown error", 1)
        assert "格式" in hint
