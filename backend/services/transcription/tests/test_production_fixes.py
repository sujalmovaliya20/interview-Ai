import sys
import types
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Stub deepgram module if local SDK version differs from pinned Docker requirements
if "deepgram" not in sys.modules:
    try:
        from deepgram import PrerecordedOptions  # noqa: F401
    except ImportError:
        dg_stub = types.ModuleType("deepgram")
        dg_stub.DeepgramClient = MagicMock()
        dg_stub.PrerecordedOptions = MagicMock()
        sys.modules["deepgram"] = dg_stub

from app.config import Settings, settings
from app.transcription.engine import TranscriptionEngine
from app.transcription.exceptions import WhisperRateLimitError
from app.transcription.models import TranscriptionResult


def test_nvidia_model_defaults_are_not_eol():
    default_settings = Settings(_env_file=None)
    eol_models = {
        "meta/llama-3.1-8b-instruct",
        "meta/llama-3.2-3b-instruct",
        "abacusai/dracarys-llama-3.1-70b-instruct",
        "mistralai/mistral-large",
    }
    assert default_settings.nvidia_primary_model not in eol_models
    assert default_settings.nvidia_fallback_model not in eol_models
    assert default_settings.nvidia_vision_model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert default_settings.nvidia_embed_model == "nvidia/nemotron-3.5-embed-1b"
    assert settings.nvidia_primary_model not in eol_models
    assert settings.nvidia_fallback_model not in eol_models


def test_groq_client_disables_sdk_retries():
    from app.transcription.groq_client import GroqTranscriptionClient

    client = GroqTranscriptionClient()
    assert client.client.max_retries == 0


@pytest.mark.asyncio
async def test_transcription_engine_rate_limit_cooldown_skips_groq():
    engine = TranscriptionEngine()
    deepgram_result = TranscriptionResult(
        text="hello",
        language_detected="en",
        duration=1.0,
        words=[],
        provider="deepgram",
        latency_ms=100.0,
    )
    engine.groq.transcribe = AsyncMock(side_effect=WhisperRateLimitError("429 Too Many Requests"))
    engine.deepgram.transcribe = AsyncMock(return_value=deepgram_result)

    res1 = await engine.transcribe(b"audio", "en", "sess-1")
    assert res1.provider == "deepgram"
    assert engine.groq.transcribe.call_count == 1
    assert engine.deepgram.transcribe.call_count == 1

    # Second call within cooldown should go straight to Deepgram without calling Groq
    res2 = await engine.transcribe(b"audio", "en", "sess-1")
    assert res2.provider == "deepgram"
    assert engine.groq.transcribe.call_count == 1
    assert engine.deepgram.transcribe.call_count == 2


@pytest.mark.asyncio
async def test_coach_start_session_handles_mem0_list_response():
    if "mem0" not in sys.modules:
        try:
            import mem0  # noqa: F401
        except ImportError:
            mem0_stub = types.ModuleType("mem0")
            mem0_stub.AsyncMemoryClient = MagicMock()
            sys.modules["mem0"] = mem0_stub

    from app.agent.coach_agent import CoachAgentRunner

    runner = CoachAgentRunner.__new__(CoachAgentRunner)
    runner._save_state = AsyncMock()
    runner.graph = MagicMock()
    runner.graph.ainvoke = AsyncMock(return_value={
        "session_id": "s1",
        "current_question": "Tell me about React.",
        "questions_asked": 0,
        "max_questions": 3,
    })

    mock_mem0 = MagicMock()
    mock_mem0.search = AsyncMock(return_value=[{"memory": "Weak in system design"}])

    mock_supabase_res = MagicMock()
    mock_supabase_res.data = [{"id": "s1"}]

    with patch("app.agent.coach_agent.supabase") as mock_sb, \
         patch("app.agent.coach_agent.get_mem0_client", return_value=mock_mem0), \
         patch("app.agent.coach_agent.get_user_resume_context", AsyncMock(return_value="")):
        mock_sb.table.return_value.insert.return_value.execute.return_value = mock_supabase_res
        result = await runner.start_session("u1", "Frontend Tech Lead", "mixed", 3)

    assert result["memories_loaded"] == 1
    assert result["session_id"] == "s1"


@pytest.mark.asyncio
async def test_chat_completion_text_falls_back_when_primary_content_is_none():
    from app.agent.coach_agent import _chat_completion_text

    empty_resp = MagicMock()
    empty_resp.choices = [MagicMock(message=MagicMock(content=None, reasoning_content=None))]

    ok_resp = MagicMock()
    ok_resp.choices = [MagicMock(message=MagicMock(content="  Tell me about React hooks.  ", reasoning_content=None))]

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[empty_resp, ok_resp])

    text = await _chat_completion_text(
        mock_client,
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=200,
        temperature=0.7,
    )
    assert text == "Tell me about React hooks."
    assert mock_client.chat.completions.create.call_count == 2

