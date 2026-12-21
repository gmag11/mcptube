"""Tests for Command Code provider configuration and .env loading."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from mcptube.config import settings
from mcptube.ingestion.vision import VisionDescriber
from mcptube.llm import (
    COMMANDCODE_DEFAULT_API_BASE,
    COMMANDCODE_SESSION_HEADER,
    LLMClient,
    resolve_provider_config,
)


class TestCommandCodeDetection:
    def test_detects_commandcode_provider(self):
        with patch.dict("os.environ", {"COMMANDCODE_API_KEY": "cc-test"}, clear=True):
            client = LLMClient()
            assert client.available is True
            assert client.model == "deepseek/deepseek-v4.1-flash"

    def test_uses_configured_commandcode_model(self, monkeypatch):
        monkeypatch.setattr(settings, "commandcode_model", "deepseek/deepseek-v4.1-flash-fast")
        with patch.dict("os.environ", {"COMMANDCODE_API_KEY": "cc-test"}, clear=True):
            config = resolve_provider_config(session_id="session-1")
            assert config.model == "deepseek/deepseek-v4.1-flash-fast"
            assert config.api_base == COMMANDCODE_DEFAULT_API_BASE
            assert config.api_key == "cc-test"
            assert config.custom_llm_provider == "openai"
            assert config.extra_headers == {COMMANDCODE_SESSION_HEADER: "session-1"}

    def test_uses_custom_api_base_override(self, monkeypatch):
        monkeypatch.setattr(settings, "llm_api_base", "https://custom.example/v1")
        with patch.dict("os.environ", {"COMMANDCODE_API_KEY": "cc-test"}, clear=True):
            config = resolve_provider_config(session_id="s1")
            assert config.api_base == "https://custom.example/v1"

    def test_commandcode_session_header_is_stable_per_client(self):
        with patch.dict("os.environ", {"COMMANDCODE_API_KEY": "cc-test"}, clear=True):
            client = LLMClient()
            with patch("mcptube.llm.litellm.completion") as mock_completion:
                mock_completion.return_value = MagicMock(
                    choices=[MagicMock(message=MagicMock(content="ok"))]
                )
                client._complete("first")
                client._complete("second")
            first = mock_completion.call_args_list[0].kwargs
            second = mock_completion.call_args_list[1].kwargs
            first_session = first["extra_headers"][COMMANDCODE_SESSION_HEADER]
            second_session = second["extra_headers"][COMMANDCODE_SESSION_HEADER]
            assert first_session == second_session
            assert 0 < len(first_session) <= 256
            assert first["api_base"] == COMMANDCODE_DEFAULT_API_BASE
            assert first["api_key"] == "cc-test"
            assert first["custom_llm_provider"] == "openai"
            assert first["model"] == "deepseek/deepseek-v4.1-flash"

    def test_provider_priority_preserves_existing_providers(self):
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "ant"}, clear=True):
            assert resolve_provider_config().model.startswith("anthropic/")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "oa"}, clear=True):
            assert resolve_provider_config().model == "gpt-4o"
        with patch.dict("os.environ", {"GOOGLE_API_KEY": "goog"}, clear=True):
            assert resolve_provider_config().model.startswith("gemini/")


class TestVisionCommandCode:
    def test_detects_commandcode_vision_model(self):
        llm = MagicMock(spec=LLMClient)
        with patch.dict("os.environ", {"COMMANDCODE_API_KEY": "cc-test"}, clear=True):
            describer = VisionDescriber(llm)
            assert describer._model == "deepseek/deepseek-v4.1-flash"

    def test_vision_completion_passes_provider_kwargs(self, tmp_path):
        frame = tmp_path / "frame.jpg"
        frame.write_bytes(b"\xff\xd8\xff\xe0fake")
        llm = MagicMock(spec=LLMClient)
        llm._session_id = "session-abc"
        with patch.dict("os.environ", {"COMMANDCODE_API_KEY": "cc-test"}, clear=True):
            describer = VisionDescriber(llm)
            with patch("mcptube.ingestion.vision.litellm.completion") as mock_completion:
                mock_completion.return_value = MagicMock(
                    choices=[MagicMock(message=MagicMock(content="Frame description."))]
                )
                describer._describe_single_frame(frame)
            kwargs = mock_completion.call_args.kwargs
            assert kwargs["api_base"] == COMMANDCODE_DEFAULT_API_BASE
            assert kwargs["api_key"] == "cc-test"
            assert kwargs["custom_llm_provider"] == "openai"
            assert kwargs["extra_headers"][COMMANDCODE_SESSION_HEADER] == "session-abc"


class TestDotEnvLoading:
    def test_loads_env_file_from_working_directory(self, tmp_path):
        (tmp_path / ".env").write_text(
            "COMMANDCODE_API_KEY=cc-from-dotenv\n"
            "MCPTUBE_LLM_API_BASE=https://env.example/v1\n",
            encoding="utf-8",
        )
        script = (
            "import os; "
            "from mcptube.config import Settings; "
            "s = Settings(); "
            "print(os.environ.get('COMMANDCODE_API_KEY')); "
            "print(s.llm_api_base)"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        )
        lines = result.stdout.strip().splitlines()
        assert lines == ["cc-from-dotenv", "https://env.example/v1"]