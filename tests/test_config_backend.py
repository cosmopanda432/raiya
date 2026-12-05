"""設定ファイル (config.yaml) と backend の配線 pin。
spec: docs/superpowers/specs/2026-10-23-config-file-design.md §3 / §4.2 / §5.2。
LLM は実際には呼ばない (urlopen / subprocess.run を差し替える)。"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)

from raiya import backend, config  # noqa: E402

LLM_ENV = ("RAIYA_BACKEND", "RAIYA_MODEL", "RAIYA_PROPOSE_MODEL", "RAIYA_LLM_CMD",
           "RAIYA_OPENAI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")

OK_BODY = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "content": [{"type": "text", "text": "ok"}]}


class _Resp:
    def __init__(self, body):
        self._buf = io.BytesIO(json.dumps(body).encode("utf-8"))

    def __enter__(self):
        return self._buf

    def __exit__(self, *exc):
        return False


class _Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.cfg_path = os.path.join(self.root, "config.yaml")
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": self.cfg_path})
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in LLM_ENV:
            os.environ.pop(k, None)
        config._reset()
        self.addCleanup(config._reset)

    def write_cfg(self, text):
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(text)
        config._reset()


class TestPrecedence(_Case):
    def test_env_over_file_over_default(self):
        # ファイル無し (not_found) でも describe は既定へ落ちる
        self.assertEqual(backend.describe("propose"), ("openai-api", backend.DEFAULT_OPENAI_API_MODEL))
        self.write_cfg("llm:\n  backend: claude-cli\n  model: file-m\n  propose_model: file-pm\n")
        self.assertEqual(backend.describe("propose"), ("claude-cli", "file-pm"))
        self.assertEqual(backend.describe(), ("claude-cli", "file-m"))
        os.environ["RAIYA_BACKEND"] = "openai-api"
        os.environ["RAIYA_PROPOSE_MODEL"] = "env-pm"
        self.assertEqual(backend.describe("propose"), ("openai-api", "env-pm"))
        self.assertEqual(backend.describe(), ("openai-api", "file-m"))

    def test_empty_env_backend_falls_to_file(self):
        self.write_cfg("llm:\n  backend: anthropic-api\n")
        os.environ["RAIYA_BACKEND"] = ""
        self.assertEqual(backend.describe()[0], "anthropic-api")

    def test_describe_does_not_raise_on_issues(self):
        self.write_cfg("llm:\n  backnd: command\n  model: m\n")
        self.assertEqual(backend.describe(), ("openai-api", "m"))

    def test_file_backend_command_runs_and_env_wins(self):
        self.write_cfg("llm:\n  backend: command\n  command: 'cat'\n")
        self.assertEqual(backend.call_llm("hello"), "hello")
        os.environ["RAIYA_LLM_CMD"] = "echo from-env"
        self.assertEqual(backend.call_llm("hello"), "from-env")


class TestFileOnlyKnobs(_Case):
    def test_timeout_reaches_urlopen_and_both_subprocesses(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["http"] = timeout
            return _Resp(OK_BODY)

        os.environ["OPENAI_API_KEY"] = "k"
        os.environ["ANTHROPIC_API_KEY"] = "k"
        for name, timeout in (("openai-api", 7), ("anthropic-api", 8.5)):
            self.write_cfg("llm:\n  backend: {}\n  timeout_sec: {}\n".format(name, timeout))
            with mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen):
                backend.call_llm("p")
            self.assertEqual(seen["http"], timeout, name)

        for name, extra in (("claude-cli", ""), ("command", "  command: x\n")):
            self.write_cfg("llm:\n  backend: {}\n  timeout_sec: 9\n{}".format(name, extra))
            with mock.patch.object(backend.subprocess, "run") as run:
                run.return_value = mock.Mock(returncode=0, stdout="out", stderr="")
                backend.call_llm("p")
            self.assertEqual(run.call_args.kwargs["timeout"], 9, name)

    def test_default_timeout_is_the_constant_read_at_call_time(self):
        self.write_cfg("")
        os.environ["RAIYA_BACKEND"] = "command"
        os.environ["RAIYA_LLM_CMD"] = "x"
        with mock.patch.object(backend.subprocess, "run") as run, \
                mock.patch.object(backend, "REQUEST_TIMEOUT_SEC", 33):
            run.return_value = mock.Mock(returncode=0, stdout="out", stderr="")
            backend.call_llm("p")
        self.assertEqual(run.call_args.kwargs["timeout"], 33)

    def test_max_completion_tokens_in_openai_payload_not_anthropic(self):
        os.environ["OPENAI_API_KEY"] = "k"
        os.environ["ANTHROPIC_API_KEY"] = "k"
        payloads = {}

        def fake_urlopen(req, timeout=None):
            payloads[req.full_url] = json.loads(req.data.decode("utf-8"))
            return _Resp(OK_BODY)

        self.write_cfg("llm:\n  openai_max_completion_tokens: 1234\n")
        with mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen):
            backend.call_llm("p", max_tokens=11)
            os.environ["RAIYA_BACKEND"] = "anthropic-api"
            backend.call_llm("p", max_tokens=11)
        self.assertEqual(payloads[backend.OPENAI_API_URL]["max_completion_tokens"], 1234)
        self.assertEqual(payloads[backend.ANTHROPIC_API_URL]["max_tokens"], backend.ANTHROPIC_MAX_TOKENS)
        self.assertNotIn("max_completion_tokens", payloads[backend.ANTHROPIC_API_URL])

    def _payloads(self, backend_names):
        """backend ごとに call_llm を 1 回呼び、urlopen に渡った payload を {url: payload} で返す (本物の API は呼ばない)。"""
        os.environ["OPENAI_API_KEY"] = "k"
        os.environ["ANTHROPIC_API_KEY"] = "k"
        payloads = {}

        def fake_urlopen(req, timeout=None):
            payloads[req.full_url] = json.loads(req.data.decode("utf-8"))
            return _Resp(OK_BODY)

        with mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen):
            for name in backend_names:
                os.environ["RAIYA_BACKEND"] = name
                backend.call_llm("p", purpose="propose")
        return payloads

    def test_no_effort_setting_leaves_anthropic_payload_without_output_config(self):
        self.write_cfg("llm:\n  backend: anthropic-api\n")
        payload = self._payloads(["anthropic-api"])[backend.ANTHROPIC_API_URL]
        self.assertNotIn("output_config", payload)
        self.assertEqual(sorted(payload), ["max_tokens", "messages", "model"])

    def test_effort_setting_reaches_anthropic_payload(self):
        for level in ("low", "medium", "high", "xhigh", "max"):
            with self.subTest(level=level):
                self.write_cfg("llm:\n  effort: {}\n".format(level))
                payload = self._payloads(["anthropic-api"])[backend.ANTHROPIC_API_URL]
                self.assertEqual(payload["output_config"], {"effort": level})
                self.assertEqual(payload["max_tokens"], backend.ANTHROPIC_MAX_TOKENS)

    def test_effort_is_not_sent_to_openai_api(self):
        self.write_cfg("llm:\n  effort: low\n")
        payloads = self._payloads(["openai-api", "anthropic-api"])
        self.assertEqual(payloads[backend.ANTHROPIC_API_URL]["output_config"], {"effort": "low"})
        self.assertNotIn("output_config", payloads[backend.OPENAI_API_URL])
        self.assertNotIn("effort", payloads[backend.OPENAI_API_URL])

    def test_explicit_settings_carry_effort_to_the_payload(self):
        # settings= を明示して渡したとき、effort は設定ファイルでなく渡した settings から運ばれる
        os.environ["ANTHROPIC_API_KEY"] = "k"
        self.write_cfg("llm:\n  backend: anthropic-api\n")
        base = backend._settings()
        self.assertIsNone(base.effort)
        sent = []

        def fake_urlopen(req, timeout=None):
            sent.append(json.loads(req.data.decode("utf-8")))
            return _Resp(OK_BODY)

        with mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen):
            backend._call_anthropic_api("p", 1, settings=base._replace(effort="high"))
            backend._call_anthropic_api("p", 1, settings=base)
            self.write_cfg("llm:\n  backend: anthropic-api\n  effort: low\n")
            backend._call_anthropic_api("p", 1, settings=base)  # ファイルが low でも、渡した settings (None) が勝つ
        self.assertEqual(sent[0]["output_config"], {"effort": "high"})
        self.assertNotIn("output_config", sent[1])
        self.assertNotIn("output_config", sent[2])

    def test_settings_resolve_effort_from_the_file_only(self):
        self.write_cfg("llm:\n  effort: xhigh\n")
        self.assertEqual(backend._settings().effort, "xhigh")
        with mock.patch.dict(os.environ, {"RAIYA_EFFORT": "low", "RAIYA_LLM_EFFORT": "low", "EFFORT": "low"}):
            self.assertEqual(backend._settings().effort, "xhigh")  # env では上書きしない
        self.write_cfg("llm:\n  model: m\n")
        self.assertIsNone(backend._settings().effort)

    def test_settings_structured_outputs_defaults_false_and_reads_file_only(self):
        self.assertIs(backend._resolve(config.get()).structured_outputs, False)
        self.write_cfg("llm:\n  model: m\n")
        self.assertIs(backend._resolve(config.get()).structured_outputs, False)
        self.write_cfg("llm:\n  structured_outputs: true\n")
        self.assertIs(backend._resolve(config.get()).structured_outputs, True)
        with mock.patch.dict(os.environ, {"RAIYA_STRUCTURED_OUTPUTS": "0", "RAIYA_LLM_STRUCTURED_OUTPUTS": "0"}):
            self.assertIs(backend._resolve(config.get()).structured_outputs, True)  # env では上書きしない
        self.write_cfg("llm:\n  structured_outputs: false\n")
        with mock.patch.dict(os.environ, {"RAIYA_STRUCTURED_OUTPUTS": "1"}):
            self.assertIs(backend._resolve(config.get()).structured_outputs, False)

    def test_effort_is_not_sent_to_subprocess_backends(self):
        self.write_cfg("llm:\n  effort: low\n  command: cat\n")
        for name in ("claude-cli", "command"):
            os.environ["RAIYA_BACKEND"] = name
            with mock.patch.object(backend.subprocess, "run") as run:
                run.return_value = mock.Mock(returncode=0, stdout="out", stderr="")
                backend.call_llm("p")
            argv = run.call_args.args[0]  # claude-cli は引数の列、command は (shell=True でなければ) 実行する列
            self.assertNotIn("low", argv, name)
            self.assertFalse([a for a in argv if "effort" in str(a)], name)

    def test_bad_effort_stops_the_call_like_any_bad_key(self):
        os.environ["ANTHROPIC_API_KEY"] = "k"
        os.environ["RAIYA_BACKEND"] = "anthropic-api"
        for text in ("ultra", "''", "3", "true", "[low]", "Low"):
            with self.subTest(text=text):
                self.write_cfg("llm:\n  effort: {}\n".format(text))
                with mock.patch.object(backend.urllib.request, "urlopen") as urlopen:
                    with self.assertRaises(backend.BackendError) as cm:
                        backend.call_llm("p")
                urlopen.assert_not_called()
                self.assertIn("llm.effort", cm.exception.reason)
                self.assertNotIn("ultra", cm.exception.reason)

    def test_default_max_completion_tokens_is_the_constant(self):
        self.write_cfg("")
        os.environ["OPENAI_API_KEY"] = "k"
        got = {}

        def fake_urlopen(req, timeout=None):
            got.update(json.loads(req.data.decode("utf-8")))
            return _Resp(OK_BODY)

        with mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen):
            backend.call_llm("p")
        self.assertEqual(got["max_completion_tokens"], backend.OPENAI_MAX_COMPLETION_TOKENS)


SCHEMA_S = {
    "type": "object",
    "properties": {"proposals": {"type": "array", "items": {"type": "string"}}},
    "required": ["proposals"],
    "additionalProperties": False,
}
REFUSAL_BODY = {"choices": [{"message": {"content": None, "refusal": "SENTINEL_REFUSAL"}, "finish_reason": "stop"}]}


class TestStructuredOutputs(_Case):
    """llm.structured_outputs と call_llm(schema=) の配線 (設計書 2026-12-05-structured-outputs-design.md §5.2・T2)。
    本物の API は呼ばない (urlopen / subprocess.run を差し替える)。"""

    def setUp(self):
        super().setUp()
        os.environ["OPENAI_API_KEY"] = "k"
        os.environ["ANTHROPIC_API_KEY"] = "k"

    def _payload(self, backend_name, schema, body=None):
        """backend_name に call_llm を 1 回呼び (purpose=propose)、urlopen に渡った payload を返す。"""
        os.environ["RAIYA_BACKEND"] = backend_name
        seen = []

        def fake_urlopen(req, timeout=None):
            seen.append(json.loads(req.data.decode("utf-8")))
            return _Resp(OK_BODY if body is None else body)

        with mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen):
            kw = {} if schema is None else {"schema": schema}
            backend.call_llm("p", purpose="propose", **kw)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def _urlopen_raising(self, make_error_or_resp):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(1)
            r = make_error_or_resp()
            if isinstance(r, Exception):
                raise r
            return r

        return calls, mock.patch.object(backend.urllib.request, "urlopen", fake_urlopen)

    # --- 新しい挙動 ---
    def test_schema_reaches_anthropic_output_config_format(self):
        self.write_cfg("llm:\n  structured_outputs: true\n")
        payload = self._payload("anthropic-api", SCHEMA_S)
        self.assertEqual(payload["output_config"], {"format": {"type": "json_schema", "schema": SCHEMA_S}})

    def test_effort_and_format_share_output_config(self):
        self.write_cfg("llm:\n  structured_outputs: true\n  effort: low\n")
        payload = self._payload("anthropic-api", SCHEMA_S)
        self.assertEqual(
            payload["output_config"], {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA_S}}
        )

    def test_schema_reaches_openai_response_format(self):
        self.write_cfg("llm:\n  structured_outputs: true\n")
        payload = self._payload("openai-api", SCHEMA_S)
        self.assertEqual(
            payload["response_format"],
            {"type": "json_schema", "json_schema": {"name": backend.OPENAI_SCHEMA_NAME, "strict": True, "schema": SCHEMA_S}},
        )
        self.assertNotIn("output_config", payload)

    def test_openai_schema_name_matches_the_api_rule(self):
        self.assertRegex(backend.OPENAI_SCHEMA_NAME, r"\A[A-Za-z0-9_-]{1,64}\Z")

    def test_openai_refusal_with_schema_is_not_retried(self):
        self.write_cfg("llm:\n  structured_outputs: true\n")
        os.environ["RAIYA_BACKEND"] = "openai-api"
        calls, patch = self._urlopen_raising(lambda: _Resp(REFUSAL_BODY))
        with patch:
            with self.assertRaises(backend.BackendError) as cm:
                backend.call_llm("p", purpose="propose", schema=SCHEMA_S)
        e = cm.exception
        self.assertIn("辞退", e.reason)
        self.assertNotIn("SENTINEL_REFUSAL", e.reason)
        self.assertIn("SENTINEL_REFUSAL", e.detail)
        self.assertIs(e.retryable, False)
        self.assertEqual(len(calls), 1)

    def test_schema_is_not_sent_when_structured_outputs_is_off(self):
        for text in ("", "llm:\n  structured_outputs: false\n"):
            with self.subTest(cfg=text):
                self.write_cfg(text)
                anth = self._payload("anthropic-api", SCHEMA_S)
                self.assertEqual(sorted(anth), ["max_tokens", "messages", "model"])
                oai = self._payload("openai-api", SCHEMA_S)
                self.assertNotIn("response_format", oai)

    def test_schema_is_not_sent_to_subprocess_backends(self):
        self.write_cfg("llm:\n  structured_outputs: true\n  command: cat\n")
        for name in ("claude-cli", "command"):
            os.environ["RAIYA_BACKEND"] = name
            calls = []
            for kw in ({}, {"schema": SCHEMA_S}):
                with mock.patch.object(backend.subprocess, "run") as run:
                    run.return_value = mock.Mock(returncode=0, stdout="out", stderr="")
                    backend.call_llm("p", purpose="propose", **kw)
                calls.append((run.call_args.args, run.call_args.kwargs))
            self.assertEqual(calls[0], calls[1], name)

    def test_http_400_with_schema_is_not_retried(self):
        self.write_cfg("llm:\n  structured_outputs: true\n")
        os.environ["RAIYA_BACKEND"] = "anthropic-api"
        calls, patch = self._urlopen_raising(
            lambda: backend.urllib.error.HTTPError(
                backend.ANTHROPIC_API_URL, 400, "x", {}, io.BytesIO(b'{"error":"SENTINEL_BODY"}')
            )
        )
        with patch:
            with self.assertRaises(backend.BackendError) as cm:
                backend.call_llm("p", purpose="propose", schema=SCHEMA_S)
        self.assertEqual(len(calls), 1)
        self.assertIs(cm.exception.retryable, False)
        self.assertNotIn("SENTINEL_BODY", cm.exception.reason)

    # --- 既存の挙動の固定 ---
    def test_on_without_schema_sends_no_format(self):
        self.write_cfg("llm:\n  structured_outputs: true\n")
        anth = self._payload("anthropic-api", None)
        self.assertNotIn("output_config", anth)
        oai = self._payload("openai-api", None)
        self.assertNotIn("response_format", oai)

    def test_openai_refusal_field_is_ignored_without_schema(self):
        self.write_cfg("")
        os.environ["RAIYA_BACKEND"] = "openai-api"
        calls, patch = self._urlopen_raising(lambda: _Resp(REFUSAL_BODY))
        with patch:
            with self.assertRaises(backend.BackendError) as cm:
                backend.call_llm("p", purpose="propose")
        self.assertIn("空の応答", cm.exception.reason)
        self.assertEqual(len(calls), backend.MAX_RETRIES + 1)


class TestFailClosed(_Case):
    def _assert_blocked(self, text, env=None):
        self.write_cfg(text)
        os.environ.update(env or {})
        with mock.patch.object(backend.urllib.request, "urlopen") as urlopen, \
                mock.patch.object(backend.subprocess, "run") as run:
            with self.assertRaises(backend.BackendError) as ctx:
                backend.call_llm("SECRET_PROMPT")
        urlopen.assert_not_called()
        run.assert_not_called()
        return ctx.exception

    def test_issue_blocks_even_when_env_is_complete(self):
        e = self._assert_blocked(
            "llm:\n  backnd: command\n",
            {"RAIYA_BACKEND": "command", "RAIYA_LLM_CMD": "cat"},
        )
        self.assertIn("設定ファイルが不正です", e.reason)
        self.assertIn("category=unknown_key key=llm", e.reason)
        self.assertNotIn("backnd", e.reason)  # 未知のキー名は reason に出さない
        self.assertIn("backnd", e.detail)

    def test_whole_file_failure_also_blocks(self):
        self._assert_blocked("- not a mapping\n", {"RAIYA_BACKEND": "command", "RAIYA_LLM_CMD": "cat"})

    def test_settings_resolved_once_no_retry(self):
        self.write_cfg("llm:\n  timeout_sec: 0\n")
        os.environ.update({"RAIYA_BACKEND": "command", "RAIYA_LLM_CMD": "cat"})
        with mock.patch.object(backend, "_settings", wraps=backend._settings) as settings:
            with self.assertRaises(backend.BackendError):
                backend.call_llm("p")
        self.assertEqual(settings.call_count, 1)

    def test_direct_call_also_resolves_and_blocks(self):
        self.write_cfg("llm:\n  model: no\n")
        os.environ["OPENAI_API_KEY"] = "k"
        with mock.patch.object(backend.urllib.request, "urlopen") as urlopen:
            with self.assertRaises(backend.BackendError):
                backend._call_openai_api("p", 10)
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
