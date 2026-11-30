"""Wire-level result contracts for fcp_list_motionvfx and fcp_inspect_library."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from fcp_mcp import server
from fcp_mcp.config import RuntimeConfig
from fcp_mcp.fcp_control import library_inspection
from fcp_mcp.motion import motionvfx
from fcp_mcp.security.paths import PathPolicy
from fcp_mcp.utils import apps
from fcp_mcp.utils import paths as utility_paths
from tests.fake_apps import EventDatabase, effect_md, make_final_cut, make_store, make_template

RESULT_MODEL_NAMES = {
    "MotionVFXEmbeddedPlugInRecord",
    "MotionVFXItemRecord",
    "MotionVFXPlugInRecord",
    "MotionVFXCollectionRecord",
    "MotionVFXContentBrowserRecord",
    "MotionVFXListResult",
    "LibraryEffectRecord",
    "LibraryClipRecord",
    "LibraryProjectRecord",
    "LibraryEventRecord",
    "ExpectedEffectRecord",
    "LibraryInspectionResult",
}


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    app = make_final_cut(tmp_path / "Applications")
    templates = tmp_path / "Motion Templates.localized"
    make_template(templates, "Titles.localized/DesignStudio/Title ELQG/Title ELQG.moti")
    store = tmp_path / "Model.sqlite"
    make_store(store, collections=[], queue=[], favorites=[], recents=[])
    monkeypatch.setattr(utility_paths, "motion_templates_dir", lambda: templates)
    monkeypatch.setattr(motionvfx, "store_path", lambda home=None: store)
    monkeypatch.setattr(apps, "find_final_cut_pro", lambda **_: app)
    database = EventDatabase()
    database.clip("Q1", effects=[effect_md("Look", "Cloud:3C001C44-127B-4BC7-A47F-4C3A088BA972")])
    database.write(tmp_path / "Lib.fcpbundle/Event/Project" / library_inspection.DATABASE_NAME)
    config = RuntimeConfig.from_env(
        {
            "FCP_MCP_OUTPUT_DIR": str(tmp_path),
            "FCP_MCP_ALLOWED_ROOTS": str(tmp_path),
            "FCP_MCP_PROFILE": "full",
        },
        home=tmp_path,
    )
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "PATHS", PathPolicy(config))
    return tmp_path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "model_name", "arguments"),
    [
        ("fcp_list_motionvfx", "MotionVFXListResult", {"query": "title"}),
        (
            "fcp_inspect_library",
            "LibraryInspectionResult",
            {
                "library_path": "Lib.fcpbundle",
                "expected_effect_uids": '["Cloud:3C001C44-127B-4BC7-A47F-4C3A088BA972"]',
            },
        ),
    ],
)
async def test_tools_publish_their_typed_models(
    environment: Path, tool_name: str, model_name: str, arguments: dict[str, object]
) -> None:
    resolved = {
        key: str(environment / value) if key == "library_path" else value
        for key, value in arguments.items()
    }
    result = await server.mcp.call_tool(tool_name, resolved)

    assert result.is_error is False
    definitions = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert definitions[tool_name].output_schema["title"] == model_name
    assert definitions[tool_name].annotations.read_only_hint is True
    models = importlib.import_module("fcp_mcp.result_models.fcpxml")
    model = getattr(models, model_name).model_validate(result.structured_content)
    assert model.schema_version == "1"


@pytest.mark.asyncio
async def test_inspect_library_error_is_coded(environment: Path) -> None:
    with pytest.raises(ToolError, match="target_not_found"):
        await server.mcp.call_tool(
            "fcp_inspect_library",
            {"library_path": str(environment / "Lib.fcpbundle"), "event": "missing"},
        )


def test_models_are_frozen_and_closed() -> None:
    fcpxml = importlib.import_module("fcp_mcp.result_models.fcpxml")
    for name in RESULT_MODEL_NAMES:
        model = getattr(fcpxml, name)
        assert model.model_config["frozen"] is True, name
        assert model.model_config["extra"] == "forbid", name
