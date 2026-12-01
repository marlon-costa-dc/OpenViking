# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: Apache-2.0

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from openviking.parse.parsers.code.ast import SkeletonExtractionResult
from openviking.parse.parsers.constants import (
    FILE_TYPE_CODE,
    FILE_TYPE_DOCUMENTATION,
    FILE_TYPE_OTHER,
)
from openviking.parse.parsers.media.utils import get_media_type
from openviking.prompts.manager import PromptManager
from openviking.storage.queuefs.semantic_processor import SemanticProcessor
from openviking.utils.token_estimation import estimate_text_tokens


def _config(vlm_available: bool = True):
    config = MagicMock()
    config.output_language_override = ""
    config.semantic.max_file_content_chars = 10000
    config.semantic.max_file_summary_input_tokens = 0
    config.semantic.max_skeleton_chars = 10000
    config.vlm.is_available.return_value = vlm_available
    config.vlm.get_completion_async = AsyncMock(return_value="LLM summary")
    return config


class _TestVLMResolver:
    def __init__(self, vlm):
        self._vlm = vlm

    async def get_vlm(self, account_id):
        del account_id
        return self._vlm


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [False, True], ids=["bundled", "repeated-content"])
async def test_document_summary_fits_the_configured_prompt_budget(tmp_path, monkeypatch, override):
    if override:
        template_dir = tmp_path / "semantic"
        template_dir.mkdir()
        (template_dir / "document_summary.yaml").write_text(
            "metadata:\n"
            "  id: semantic.document_summary\n"
            "  name: Repeated content\n"
            "  description: Summarize repeated input\n"
            "  version: '1'\n"
            "  language: en\n"
            "  category: semantic\n"
            "template: |\n"
            "  {{ file_name }}\n"
            "  {{ content }}\n"
            "  {{ content }}\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "openviking.storage.queuefs.semantic_processor.render_prompt",
            PromptManager(templates_dir=tmp_path).render,
        )
    config = _config()
    config.semantic.max_file_summary_input_tokens = 512
    content = "StartMarker\n" + "projeto e integração atual\n" * 220 + "EndMarker"
    fs = MagicMock()
    fs.read_file = AsyncMock(return_value=content)

    with (
        patch(
            "openviking.storage.queuefs.semantic_processor.get_openviking_config",
            return_value=config,
        ),
        patch("openviking.storage.queuefs.semantic_processor.get_viking_fs", return_value=fs),
    ):
        processor = SemanticProcessor(vlm_resolver=_TestVLMResolver(config.vlm))
        result = await processor._generate_text_summary(
            "viking://resources/sample.md", "sample.md", asyncio.Semaphore(1)
        )

    prompt = config.vlm.get_completion_async.await_args.args[0]
    assert result["summary"] == "LLM summary"
    assert estimate_text_tokens(prompt) <= 512
    assert "StartMarker" in prompt and "EndMarker" in prompt
    assert content not in prompt


async def _generate(extraction=None, vlm_available=True):
    config = _config(vlm_available)
    fs = MagicMock()
    fs.read_file = AsyncMock(return_value="def run():\n    return 1\n")
    patches = [
        patch(
            "openviking.storage.queuefs.semantic_processor.get_openviking_config",
            return_value=config,
        ),
        patch(
            "openviking.storage.queuefs.semantic_processor.get_viking_fs",
            return_value=fs,
        ),
    ]
    if extraction is not None:
        patches.append(
            patch(
                "openviking.parse.parsers.code.ast.extract_skeleton_result",
                return_value=extraction,
            )
        )

    with patches[0], patches[1]:
        if extraction is None:
            result = await SemanticProcessor(
                vlm_resolver=_TestVLMResolver(config.vlm)
            )._generate_text_summary(
                "viking://resources/sample.py",
                "sample.py",
                asyncio.Semaphore(1),
            )
        else:
            with patches[2]:
                result = await SemanticProcessor(
                    vlm_resolver=_TestVLMResolver(config.vlm)
                )._generate_text_summary(
                    "viking://resources/sample.py",
                    "sample.py",
                    asyncio.Semaphore(1),
                )
    return result, config


@pytest.mark.asyncio
async def test_useful_skeleton_skips_llm_even_when_vlm_unavailable():
    extraction = SkeletonExtractionResult(
        text="# sample.py [Python]\n\ndef run()",
        provider="process",
        should_fallback_to_llm=False,
        reason="process extraction succeeded",
    )
    result, config = await _generate(extraction, vlm_available=False)
    assert result["summary"] == extraction.text
    config.vlm.get_completion_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_skeleton_calls_llm_fallback():
    extraction = SkeletonExtractionResult(
        text=None,
        provider="llm",
        should_fallback_to_llm=True,
        reason="unsupported",
    )
    result, config = await _generate(extraction)
    assert result["summary"] == "LLM summary"
    config.vlm.get_completion_async.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_skeleton_without_vlm_returns_empty_summary():
    extraction = SkeletonExtractionResult(
        text=None,
        provider="llm",
        should_fallback_to_llm=True,
        reason="unsupported",
    )
    result, config = await _generate(extraction, vlm_available=False)
    assert result["summary"] == ""
    config.vlm.get_completion_async.assert_not_awaited()


def test_cuda_extensions_are_dispatched_as_code():
    processor = SemanticProcessor()
    assert processor._detect_file_type("kernel.cu") == FILE_TYPE_CODE
    assert processor._detect_file_type("common.cuh") == FILE_TYPE_CODE


def test_documentation_extensions_are_dispatched_before_code_skeleton_support():
    processor = SemanticProcessor()
    with patch(
        "openviking.parse.parsers.code.ast.providers.supports_code_skeleton",
        return_value=True,
    ):
        assert processor._detect_file_type("README.md") == FILE_TYPE_DOCUMENTATION


def test_process_supported_extensions_are_dispatched_as_code():
    processor = SemanticProcessor()
    assert processor._detect_file_type("main.tf") == FILE_TYPE_CODE


def test_process_denied_non_code_formats_are_not_dispatched_as_code():
    processor = SemanticProcessor()
    assert processor._detect_file_type("request.http") == FILE_TYPE_OTHER


def test_legacy_code_extensions_remain_fallback_when_skeleton_is_unsupported():
    processor = SemanticProcessor()
    with patch(
        "openviking.parse.parsers.code.ast.providers.supports_code_skeleton",
        return_value=False,
    ):
        assert processor._detect_file_type("sample.py") == FILE_TYPE_CODE


def test_plain_ts_extension_is_not_dispatched_as_video():
    assert get_media_type("viking://resources/sample.ts", None) is None
