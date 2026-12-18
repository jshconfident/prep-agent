"""Deep Agent assembly."""

from __future__ import annotations

import os
import re
from pathlib import Path

from deepagents import GeneralPurposeSubagentProfile, HarnessProfile, create_deep_agent, register_harness_profile
from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import WriteResult
from langchain.agents.middleware import TodoListMiddleware
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import InMemorySaver

from .grounding import guard_briefing
from .prompts import RESEARCHER_PROMPT, SYSTEM_PROMPT
from .store import Store
from .tools import ACTION_TOOLS, build_tools

# Default: a local model through Ollama — no API key, no external LLM API.
DEFAULT_MODEL = "ollama:qwen3:8b"

# Keep the tool list small: built-ins this agent never needs only cost context
# (and confuse small local models). Our own context-researcher replaces the
# generic general-purpose subagent.
_PROFILE = HarnessProfile(
    excluded_tools=frozenset({"execute", "glob", "grep", "edit_file", "delete"}),
    general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
)
for _key in ("ollama", "google_genai", "anthropic", "openai"):
    register_harness_profile(_key, _PROFILE)


class WorkspaceBackend(FilesystemBackend):
    """FilesystemBackend that also works on Windows.

    On Windows, Path.resolve() of a not-yet-existing path can come back with the
    long-path prefix (\\\\?\\C:\\...), which makes the upstream root check reject
    legitimate paths such as a new /outputs/<date>/ folder.

    It also refuses to save a briefing that is not backed by what the agent read
    (see grounding.py), and a briefing for something outside this run's scope.
    """

    store: Store | None = None

    def write(self, file_path: str, content: str) -> WriteResult:
        m = re.match(r"((?:evt|mail)-\d+)(?:_.*)?_briefing\.md$", file_path.replace("\\", "/").rsplit("/", 1)[-1])
        if m and self.store is not None:
            with self.store._lock:
                problem, content = guard_briefing(m.group(1), content, self.store)
            if problem:
                return WriteResult(error=problem)
        elif self.store is not None and self.store.scope is not None and "/outputs/" in "/" + file_path.replace("\\", "/"):
            # any other name would go around the grounding check (a page of invented figures once did)
            ids = ", ".join(f"{i}_briefing.md" for i in self.store.scope)
            return WriteResult(error=f"저장 안 됨. /outputs 에는 브리핑만 저장하고 파일 이름은 대상 id 로 시작한다: {ids}. "
                                     "메일 초안은 파일로 쓰지 말고 send_email 로 제안하라.")
        return super().write(file_path, content)

    def _resolve_path(self, key: str) -> Path:
        if not (self.virtual_mode and os.name == "nt"):
            return super()._resolve_path(key)
        vpath = key if key.startswith("/") else "/" + key
        if ".." in vpath or vpath.startswith("~"):
            raise ValueError("Path traversal not allowed")
        full = Path(os.path.normpath(self.cwd / vpath.lstrip("/")))
        s = str(full)
        if s.startswith("\\\\?\\"):
            full = Path(s[4:])
        try:
            full.relative_to(self.cwd)
        except ValueError:
            raise ValueError(f"Path:{full} outside root directory: {self.cwd}") from None
        return full


def make_model():
    name = os.getenv("PREP_MODEL", DEFAULT_MODEL)
    kwargs = {}
    if name.startswith("ollama:"):
        # system prompt + tool schemas alone are ~9k tokens; a full run grows past 16k
        kwargs["num_ctx"] = int(os.getenv("PREP_NUM_CTX", "32768"))
        # One reply once ran past 15,000 tokens in a repetition loop and blocked the run for 16 minutes.
        # The longest useful reply in 1,684 calls was 1,213 tokens; a cut reply is picked up by the self-check.
        kwargs["num_predict"] = int(os.getenv("PREP_NUM_PREDICT", "2048"))
        kwargs["client_kwargs"] = {"timeout": float(os.getenv("PREP_TIMEOUT", "600"))}
        kwargs["temperature"] = 0
        kwargs["reasoning"] = os.getenv("PREP_REASONING", "false").lower() == "true"
        if os.getenv("OLLAMA_HOST"):
            kwargs["base_url"] = os.environ["OLLAMA_HOST"]
    if name.startswith("google_genai:gemini-3"):
        # Gemini 3 thinks at "high" by default (~8s per call); "low" keeps a full run at a few minutes.
        kwargs["thinking_level"] = os.getenv("PREP_THINKING", "low")
    if os.getenv("PREP_TEMPERATURE"):
        kwargs["temperature"] = float(os.environ["PREP_TEMPERATURE"])
    return init_chat_model(name, **kwargs)


def build_agent(store: Store, workspace: Path):
    tools = build_tools(store, workspace)
    researcher = {
        "name": "context-researcher",
        "description": "회의 하나(또는 메일 하나)의 관련 메일·지난 회의록·문서를 조사해 출처가 달린 요약을 돌려준다. 외부 미팅 브리핑 전에 사용.",
        "system_prompt": RESEARCHER_PROMPT,
        "tools": tools["read"],
    }
    backend = WorkspaceBackend(root_dir=workspace, virtual_mode=True)
    backend.store = store
    agent = create_deep_agent(
        model=make_model(),
        tools=tools["read"] + tools["decide"] + tools["act"] + tools["personalize"],
        system_prompt=SYSTEM_PROMPT,
        subagents=[researcher],
        # planning tool (write_todos) is not part of the default stack in deepagents 0.7
        middleware=[TodoListMiddleware()],
        memory=["/memory/AGENTS.md"],
        backend=backend,
        interrupt_on={name: {"allowed_decisions": ["approve", "edit", "reject"]} for name in ACTION_TOOLS},
        checkpointer=InMemorySaver(),
        name="prep-agent",
    )
    return agent
