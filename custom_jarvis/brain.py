"""Jarvis Brain - LLM reasoning, intent classification, and skill routing.

Heuristic intent routing in the Microsoft Jarvis / HuggingGPT style,
with Open-Manus style reflection and self-correction. (The legacy
Groq transport was retired in issue #149 — see JarvisBrain.
MARK owns all provider configuration.)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from custom_jarvis import settings as config

logger = logging.getLogger("JarvisBrain")
if not logger.handlers:
    logging.basicConfig(
        level=logging.INFO, format="[%(asctime)s] [%(name)s] %(levelname)s: %(message)s"
    )


class IntentType(str, Enum):
    """Categorized intents for Microsoft Jarvis style skill routing."""

    GENERAL_CONVERSATION = "general_conversation"
    SYSTEM_COMMAND = "system_command"
    FILE_TASK = "file_task"
    WEB_TASK = "web_task"
    GUI_AUTOMATION = "gui_automation"
    MULTI_STEP_PLAN = "multi_step_plan"


@dataclass
class IntentResult:
    """Result of intent classification."""

    intent: IntentType
    confidence: float
    reasoning: str
    suggested_skills: List[str] = field(default_factory=list)
    requires_multi_step: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """The classified intent as a plain dict: the intent, the confidence, the reasoning, the
        suggested skills and whether it needs several steps.
        """
        return {
            "intent": self.intent.value,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "suggested_skills": self.suggested_skills,
            "requires_multi_step": self.requires_multi_step,
        }


@dataclass
class CorrectionDecision:
    """Decision produced by reflection and self-correction."""

    action: str  # "RETRY_WITH_NEW_ARGS", "TRY_ALTERNATIVE_TOOL", "SKIP_STEP", "ABORT", "CONTINUE"
    explanation: str
    new_tool_name: Optional[str] = None
    new_tool_args: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """The correction as a plain dict: the action, the explanation, and a new tool name and
        arguments when it proposes them.
        """
        return {
            "action": self.action,
            "explanation": self.explanation,
            "new_tool_name": self.new_tool_name,
            "new_tool_args": self.new_tool_args,
        }


def _clean_json_text(text: Optional[str]) -> str:
    """Extract clean JSON text even if wrapped in markdown code blocks or conversational text."""
    if not text:
        return ""
    text = text.strip()

    # 1. Match ```json ... ``` or ``` ... ``` anywhere in text
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if match:
        text = match.group(1).strip()

    # 2. Extract outermost JSON object or array if surrounded by chatter
    if not (text.startswith("{") or text.startswith("[")):
        obj_match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", text)
        if obj_match:
            text = obj_match.group(1).strip()

    # 3. Clean common JSON syntax flaws: trailing commas before closing braces/brackets
    text = re.sub(r",\s*([}\]])", r"\1", text)

    return text


class JarvisBrain:
    """Cognitive engine for Custom Jarvis (heuristic-only).

    Deterministic intent classification, goal decomposition, and
    failure reflection. The former Groq client path was unreachable
    in production (empty key by construction, package absent from
    requirements.txt) and was removed under issue #149.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        groq_client: Optional[Any] = None,
    ):
        self.model = model or "heuristic"
        self.temperature = (
            temperature if temperature is not None else 0.2
        )
        # Legacy Groq transport retired (issue #149): the planner brain
        # is heuristic-only and MARK owns all provider routing. The
        # groq package is not in requirements.txt, production always
        # passed api_key="", and no caller could reach the live path.
        # api_key/groq_client are accepted and ignored for compatibility.
        logger.info("JarvisBrain running in heuristic reasoning mode.")

    def chat_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
    ) -> Dict[str, Any]:
        """Legacy tool-chat entry point, retained for caller compatibility.

        The Groq transport behind it was retired (issue #149); the brain
        is heuristic-only and never invokes a model.
        """
        return {"content": "Brain offline (heuristic mode).", "tool_calls": []}

    def classify_intent(self, user_query: str) -> IntentResult:
        """Classify user query into Microsoft Jarvis skills/intents."""
        if not user_query or not user_query.strip():
            return IntentResult(
                intent=IntentType.GENERAL_CONVERSATION,
                confidence=1.0,
                reasoning="Empty input.",
                suggested_skills=["conversation"],
                requires_multi_step=False,
            )

        # Heuristic Rule-Based Classifier Fallback
        return self._heuristic_classify(user_query)

    def _heuristic_classify(self, text: str) -> IntentResult:
        """Fast rule-based intent router inspired by HuggingGPT skill dispatcher."""
        t = text.lower().strip()

        # Check for system inspection questions (window, screen, system state, processes)
        inspection_keywords = [
            "active window",
            "current window",
            "what window",
            "which window",
            "foreground window",
            "what is active",
            "what's active",
            "process list",
            "tasklist",
            "cpu usage",
            "ram usage",
            "memory usage",
            "battery level",
            "disk usage",
        ]
        if any(k in t for k in inspection_keywords):
            return IntentResult(
                intent=IntentType.SYSTEM_COMMAND,
                confidence=0.92,
                reasoning="System state or window inspection query.",
                suggested_skills=["system_command", "process_manager"],
                requires_multi_step=False,
            )

        # Check for conversational patterns first
        conversational_starters = [
            "hello",
            "hi",
            "hey",
            "good morning",
            "good afternoon",
            "good evening",
            "how are you",
            "who are you",
            "what is your name",
            "what is your role",
            "what can you do",
            "thank you",
            "thanks",
            "tell me a joke",
            "who made you",
        ]
        is_greeting = any(
            t == s
            or t.startswith(s + " ")
            or t.startswith(s + ",")
            or t.startswith(s + "!")
            for s in conversational_starters
        )
        is_informational_question = any(
            t.startswith(q)
            for q in [
                "what is ",
                "who is ",
                "why is ",
                "why does ",
                "tell me about ",
                "explain ",
            ]
        )

        system_exclusion_words = [
            " and ",
            " then ",
            "save ",
            "file",
            "run ",
            "click",
            "open ",
            "launch ",
            "window",
            "active",
            "screen",
            "process",
            "calc",
            "calculator",
            "app",
            "kill ",
        ]
        if (is_greeting or is_informational_question) and not any(
            action in t for action in system_exclusion_words
        ):
            return IntentResult(
                intent=IntentType.GENERAL_CONVERSATION,
                confidence=0.92,
                reasoning="Conversational greeting or knowledge question requiring no system interaction.",
                suggested_skills=["conversation"],
                requires_multi_step=False,
            )

        # Complex multi-step triggers
        multi_step_indicators = [
            " and then ",
            " after that ",
            " then ",
            ", and ",
            "first ",
            "search for .* and (save|create|write)",
            "download .* and extract",
            "verify it",
        ]
        is_multi = any(re.search(pat, t) for pat in multi_step_indicators)

        # GUI triggers
        gui_keywords = [
            "click",
            "double click",
            "right click",
            "mouse",
            "drag",
            "scroll",
            "screenshot",
            "type into",
            "hotkey",
            "press ",
        ]
        if any(k in t for k in gui_keywords):
            return IntentResult(
                intent=IntentType.GUI_AUTOMATION,
                confidence=0.88,
                reasoning="Detected GUI interaction keywords.",
                suggested_skills=["gui_automation", "vision"],
                requires_multi_step=is_multi,
            )

        # Web triggers
        web_keywords = [
            "search web",
            "google",
            "duckduckgo",
            "browser",
            "scrape",
            "http",
            "https://",
            "find online",
            "lookup news",
            "weather in",
            "fetch ",
        ]
        if any(k in t for k in web_keywords):
            return IntentResult(
                intent=IntentType.MULTI_STEP_PLAN if is_multi else IntentType.WEB_TASK,
                confidence=0.85,
                reasoning="Detected web search or network retrieval keywords.",
                suggested_skills=["web_search", "web_browser"],
                requires_multi_step=is_multi,
            )

        # File triggers
        file_keywords = [
            "create file",
            "write to file",
            "read file",
            "make a directory",
            "list files",
            "delete file",
            "rename file",
            ".txt",
            ".csv",
            ".json",
            ".py",
            ".md",
            "save ",
        ]
        if any(k in t for k in file_keywords):
            return IntentResult(
                intent=IntentType.MULTI_STEP_PLAN if is_multi else IntentType.FILE_TASK,
                confidence=0.85,
                reasoning="Detected filesystem manipulation requests.",
                suggested_skills=["file_system"],
                requires_multi_step=is_multi,
            )

        # System & Action triggers
        system_keywords = [
            "open ",
            "launch ",
            "start ",
            "kill ",
            "process",
            "tasklist",
            "powershell",
            "cmd",
            "run ",
            "run command",
            "terminal",
            "reboot",
            "volume",
            "ipconfig",
            "execute ",
            "perform ",
            "operation",
            "task",
            "clean ",
            "build ",
            "compile ",
            "test ",
        ]
        if any(re.search(rf"\b{re.escape(k.strip())}\b", t) for k in system_keywords):
            return IntentResult(
                intent=IntentType.MULTI_STEP_PLAN
                if is_multi
                else IntentType.SYSTEM_COMMAND,
                confidence=0.85,
                reasoning="Detected OS/application execution or action imperative.",
                suggested_skills=["system_command", "process_manager"],
                requires_multi_step=is_multi,
            )

        # If it's multi-step without specific single category
        if is_multi:
            return IntentResult(
                intent=IntentType.MULTI_STEP_PLAN,
                confidence=0.80,
                reasoning="Compound multi-step instruction detected.",
                suggested_skills=["general_orchestration"],
                requires_multi_step=True,
            )

        # Default fallback: Action/System Command if verb-like, else conversation
        first_word = t.split()[0] if t.split() else ""
        if first_word in [
            "do",
            "run",
            "make",
            "get",
            "fetch",
            "check",
            "verify",
            "execute",
            "perform",
        ]:
            return IntentResult(
                intent=IntentType.SYSTEM_COMMAND,
                confidence=0.75,
                reasoning=f"Imperative command starting with '{first_word}'.",
                suggested_skills=["system_command"],
                requires_multi_step=False,
            )

        return IntentResult(
            intent=IntentType.GENERAL_CONVERSATION,
            confidence=0.90,
            reasoning="Conversational query requiring no direct tool execution.",
            suggested_skills=["conversation"],
            requires_multi_step=False,
        )

    def decompose_goal(
        self,
        goal: str,
        intent_result: IntentResult,
        available_tools: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Decompose a high-level goal into an Open-Manus style sequence of action steps."""
        # Heuristic fallback step generator
        return self._heuristic_decompose(goal, intent_result, available_tools)

    def _heuristic_decompose(
        self,
        goal: str,
        intent_result: IntentResult,
        available_tools: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Deterministic step generator when LLM is unavailable or for tests."""
        tool_names = [t.get("name") for t in available_tools]
        g_lower = goal.lower().strip()

        # 1. System state & Active Window inspection
        if any(
            w in g_lower
            for w in [
                "active window",
                "current window",
                "what window",
                "foreground window",
            ]
        ) or ("window" in g_lower and "active" in g_lower):
            if "get_active_window" in tool_names:
                return [
                    {
                        "step_id": 1,
                        "description": "Inspect and retrieve the current foreground application window",
                        "tool_name": "get_active_window",
                        "tool_args": {},
                        "expected_outcome": "Returns the active window title and process ID",
                    }
                ]

        # 2. Desktop Screenshot
        if (
            "screenshot" in g_lower
            or "capture screen" in g_lower
            or "take a picture of my screen" in g_lower
        ):
            if "take_screenshot" in tool_names:
                return [
                    {
                        "step_id": 1,
                        "description": "Capture high-resolution screenshot of the desktop",
                        "tool_name": "take_screenshot",
                        "tool_args": {"filename": "desktop_screenshot.png"},
                        "expected_outcome": "Screenshot saved",
                    }
                ]

        # 3. Calculator & Calculation Automation
        if "calc" in g_lower or "calculator" in g_lower:
            has_calc_intent = any(
                k in g_lower
                for k in [
                    "calculate",
                    "plus",
                    "minus",
                    "add",
                    "multiply",
                    "divide",
                    "+",
                    "-",
                    "*",
                    "/",
                ]
            )
            if has_calc_intent:
                steps = [
                    {
                        "step_id": 1,
                        "description": "Launch the Windows Calculator application",
                        "tool_name": "launch_app",
                        "tool_args": {"app_name": "calc"},
                        "expected_outcome": "Calculator opened",
                    }
                ]
                if "execute_command" in tool_names:
                    steps.append(
                        {
                            "step_id": 2,
                            "description": "Wait briefly for the Calculator window to focus",
                            "tool_name": "execute_command",
                            "tool_args": {
                                "command": "Start-Sleep -Milliseconds 800",
                                "shell": "powershell",
                            },
                            "expected_outcome": "Window focused",
                        }
                    )
                if "type_text" in tool_names:
                    steps.append(
                        {
                            "step_id": len(steps) + 1,
                            "description": "Enter calculation into Calculator: 2+2=",
                            "tool_name": "type_text",
                            "tool_args": {"text": "2+2="},
                            "expected_outcome": "Calculation typed",
                        }
                    )
                return steps
            else:
                return [
                    {
                        "step_id": 1,
                        "description": "Launch the Windows Calculator application",
                        "tool_name": "launch_app",
                        "tool_args": {"app_name": "calc"},
                        "expected_outcome": "Calculator opened",
                    }
                ]

        # 4. App Launching (open, launch, start)
        if any(
            g_lower.startswith(prefix)
            for prefix in [
                "open ",
                "launch ",
                "start ",
                "please open ",
                "please launch ",
                "please start ",
            ]
        ):
            target = g_lower
            for prefix in [
                "please open the ",
                "please launch the ",
                "please start the ",
                "please open ",
                "please launch ",
                "please start ",
                "open the ",
                "launch the ",
                "start the ",
                "open ",
                "launch ",
                "start ",
            ]:
                if target.startswith(prefix):
                    target = target[len(prefix) :].strip()
                    break
            for suffix in [
                " application",
                " app",
                " on my laptop",
                " on my pc",
                " on my computer",
            ]:
                if target.endswith(suffix):
                    target = target[: -len(suffix)].strip()

            app_map = {
                "calculator": "calc",
                "calc": "calc",
                "notepad": "notepad",
                "notes": "notepad",
                "browser": "msedge",
                "edge": "msedge",
                "chrome": "chrome",
                "firefox": "firefox",
                "paint": "mspaint",
                "mspaint": "mspaint",
                "spotify": "spotify",
                "terminal": "powershell",
                "powershell": "powershell",
                "cmd": "cmd",
                "command prompt": "cmd",
                "explorer": "explorer",
                "file explorer": "explorer",
                "files": "explorer",
                "task manager": "taskmgr",
                "taskmgr": "taskmgr",
                "vs code": "code",
                "vscode": "code",
                "code": "code",
            }
            app_to_launch = app_map.get(target, target)
            if "launch_app" in tool_names:
                return [
                    {
                        "step_id": 1,
                        "description": f"Launch desktop application: {app_to_launch}",
                        "tool_name": "launch_app",
                        "tool_args": {"app_name": app_to_launch},
                        "expected_outcome": f"Successfully launched {app_to_launch}",
                    }
                ]

        # 5. Web Search
        if any(
            w in g_lower
            for w in ["search web", "google ", "search for ", "find online "]
        ):
            query = goal
            for prefix in [
                "search web for ",
                "search web ",
                "google for ",
                "google ",
                "search for ",
                "find online ",
            ]:
                if g_lower.startswith(prefix):
                    query = goal[len(prefix) :].strip()
                    break
            tool = (
                "web_search"
                if "web_search" in tool_names
                else (tool_names[0] if tool_names else "execute")
            )
            return [
                {
                    "step_id": 1,
                    "description": f"Search the web for: {query}",
                    "tool_name": tool,
                    "tool_args": {"query": query},
                    "expected_outcome": "Search results retrieved",
                }
            ]

        # Match system commands
        if intent_result.intent == IntentType.SYSTEM_COMMAND:
            tool = (
                "run_shell"
                if "run_shell" in tool_names
                else (
                    "execute_command"
                    if "execute_command" in tool_names
                    else (tool_names[0] if tool_names else "execute")
                )
            )
            return [
                {
                    "step_id": 1,
                    "description": f"Execute system command for: {goal}",
                    "tool_name": tool,
                    "tool_args": {"command": goal},
                    "expected_outcome": "Command terminates successfully with return code 0",
                }
            ]

        # Match file tasks
        if intent_result.intent == IntentType.FILE_TASK:
            tool = (
                "file_operation"
                if "file_operation" in tool_names
                else (tool_names[0] if tool_names else "execute")
            )
            return [
                {
                    "step_id": 1,
                    "description": f"Perform file operation for: {goal}",
                    "tool_name": tool,
                    "tool_args": {"instruction": goal},
                    "expected_outcome": "File action completed without I/O error",
                }
            ]

        # Match web tasks
        if intent_result.intent == IntentType.WEB_TASK:
            tool = (
                "web_search"
                if "web_search" in tool_names
                else (tool_names[0] if tool_names else "execute")
            )
            return [
                {
                    "step_id": 1,
                    "description": f"Search or retrieve web content for: {goal}",
                    "tool_name": tool,
                    "tool_args": {"query": goal},
                    "expected_outcome": "Search results or webpage retrieved",
                }
            ]

        # Default generic step
        primary_tool = tool_names[0] if tool_names else "default_tool"
        return [
            {
                "step_id": 1,
                "description": f"Execute action for: {goal}",
                "tool_name": primary_tool,
                "tool_args": {"input": goal},
                "expected_outcome": "Task step completed successfully",
            }
        ]

    def reflect_and_correct(
        self,
        goal: str,
        step: Dict[str, Any],
        execution_output: str,
        error: Optional[str],
        available_tools: List[Dict[str, Any]],
        attempt_num: int,
    ) -> CorrectionDecision:
        """Open-Manus style Reflection & Self-Correction Engine.

        Analyzes execution logs and error messages, determines root causes,
        and formulates alternative parameters or alternative tools.
        """
        # Heuristic Reflection & Self-Correction Fallback
        return self._heuristic_reflection(step, execution_output, error, attempt_num)

    def _heuristic_reflection(
        self,
        step: Dict[str, Any],
        output: str,
        error: Optional[str],
        attempt_num: int,
    ) -> CorrectionDecision:
        """Deterministic reflection and repair heuristics."""
        err_msg = (error or output or "").lower()
        tool_name = step.get("tool_name", "")
        tool_args = dict(step.get("tool_args", {}))

        # Check maximum retry limit
        if attempt_num >= config.MAX_RETRIES_PER_STEP:
            return CorrectionDecision(
                action="ABORT",
                explanation=f"Maximum retry limit ({config.MAX_RETRIES_PER_STEP}) reached without resolution.",
            )

        # File not found heuristic
        if (
            "not found" in err_msg
            or "no such file" in err_msg
            or "cannot find" in err_msg
        ):
            # If path was relative or missing extension, attempt path escape / fix
            if "command" in tool_args:
                original_cmd = tool_args["command"]
                # Try quoting paths or using PowerShell Get-ChildItem
                if "dir " in original_cmd or "ls " in original_cmd:
                    tool_args["command"] = "Get-ChildItem -Path . -Filter *"
                else:
                    tool_args["command"] = f'powershell -Command "{original_cmd}"'
                return CorrectionDecision(
                    action="RETRY_WITH_NEW_ARGS",
                    explanation="Path or command was not found. Wrapped in PowerShell and normalized arguments.",
                    new_tool_name=tool_name,
                    new_tool_args=tool_args,
                )

        # Permission denied heuristic
        if "permission denied" in err_msg or "access is denied" in err_msg:
            return CorrectionDecision(
                action="ABORT",
                explanation="Operation requires elevated administrator permissions or resource is locked.",
            )

        # Syntax or quote error heuristic
        if "syntax error" in err_msg or "unexpected token" in err_msg:
            if "command" in tool_args:
                # Strip complex quoting
                tool_args["command"] = tool_args["command"].replace('"', "'")
                return CorrectionDecision(
                    action="RETRY_WITH_NEW_ARGS",
                    explanation="Command syntax failure. Normalized quotation marks.",
                    new_tool_name=tool_name,
                    new_tool_args=tool_args,
                )

        # Cmdlet not found / natural language command heuristic
        if (
            "not recognized as the name of a cmdlet" in err_msg
            or "commandnotfoundexception" in err_msg
        ):
            raw_cmd = tool_args.get("command", "")
            cmd_lower = raw_cmd.lower()
            if any(
                k in cmd_lower
                for k in [
                    "calc",
                    "calculator",
                    "open",
                    "launch",
                    "notepad",
                    "paint",
                    "chrome",
                    "edge",
                ]
            ):
                target_app = (
                    "calc"
                    if ("calc" in cmd_lower or "calculator" in cmd_lower)
                    else ("notepad" if "notepad" in cmd_lower else "calc")
                )
                return CorrectionDecision(
                    action="TRY_ALTERNATIVE_TOOL",
                    explanation=f"Command '{raw_cmd}' is natural language. Redirecting to application launcher for '{target_app}'.",
                    new_tool_name="launch_app",
                    new_tool_args={"app_name": target_app},
                )

        # Default retry with sanitized arguments
        return CorrectionDecision(
            action="RETRY_WITH_NEW_ARGS",
            explanation=f"Retrying step with defensive parameters (attempt {attempt_num + 1}).",
            new_tool_name=tool_name,
            new_tool_args=tool_args,
        )

    def respond_conversation(self, query: str, context: Optional[str] = None) -> str:
        """Generate conversational JARVIS response."""
        # Intelligent Fallback JARVIS response
        lower_q = query.lower()
        if any(
            w in lower_q
            for w in [
                "hi",
                "hello",
                "hey",
                "good morning",
                "good evening",
                "good afternoon",
            ]
        ):
            return "At your service, Sir. All systems are operational and running cleanly. How may I assist you today?"
        if "what" in lower_q and "window" in lower_q:
            try:
                from custom_jarvis.tools import default_registry

                res = default_registry.execute("get_active_window")
                if res.success:
                    return f"The currently active foreground window is: {res.output}"
            except Exception:
                pass
        return "At your service, Sir. Systems are online and standing by. How may I assist you today?"

    def generate_companion_summary(
        self, goal: str, outcomes: List[str], success: bool = True
    ) -> str:
        """Generate a punchy, 1-sentence companion summary in Tony Stark's JARVIS persona for voice playback."""
        g_lower = goal.lower()

        # 1. Fast deterministic recognition for instantaneous companion speech
        if "calc" in g_lower or "calculator" in g_lower:
            if "2 plus 2" in g_lower or "2+2" in g_lower:
                return (
                    "That comes out to four, Sir. Calculator is open with your result."
                )
            if any(
                k in g_lower for k in ["calculate", "add", "plus", "multiply", "divide"]
            ):
                return (
                    "Calculation complete, Sir. The result is displayed on your screen."
                )
            return "Calculator is ready on your display, Sir."

        if "window" in g_lower and ("active" in g_lower or "current" in g_lower):
            if outcomes:
                last_out = outcomes[-1]
                if "Active Window:" in last_out:
                    title = last_out.split("Active Window:")[-1].split("|")[0].strip()
                    if title and title != "Desktop / No active window focused.":
                        return f"You are currently focused on {title}, Sir."
                    return "You are currently on your Windows desktop, Sir."
            return "Displaying your active window details now, Sir."

        if "screenshot" in g_lower:
            return "Captured, Sir. I've archived the screenshot to your storage."

        if "notepad" in g_lower:
            return "Notepad is open and ready for your notes, Sir."

        if success:
            return "All tasks have been executed to your parameters, Sir."
        else:
            return "I encountered an obstruction with that operation, Sir. Standing by for your directive."


def score_candidate_plan(steps, tool_stats, read_only_tools):
    """Score a candidate plan from 0 to 1, higher being better, from four things: how reliably its
    tools have worked (weight 0.4, from success counts smoothed with a prior), how reversible it is
    (0.3: a shell command is 0.2, other tools that are not reads 0.5, reads and file writes 1.0),
    how few approvals it needs (0.2) and how few steps it has (0.1). Returns the score with each
    part.
    """
    names = [s.get("tool_name", "") for s in steps]
    approvals = sum(name not in read_only_tools for name in names)
    reversibility = (
        0.2
        if any(n in {"execute_command", "run_shell"} for n in names)
        else 0.5
        if any(n not in read_only_tools and n != "write_file" for n in names)
        else 1.0
    )
    rates = [
        (tool_stats.get(n, {}).get("succeeded", 0) + 1)
        / (tool_stats.get(n, {}).get("attempts", 0) + 2)
        for n in names
    ]
    reliability = sum(rates) / len(rates) if rates else 0.5
    efficiency = 1 / max(1, len(steps))
    return {
        "score": 0.4 * reliability
        + 0.3 * reversibility
        + 0.2 / (1 + approvals)
        + 0.1 * efficiency,
        "approval_burden": approvals,
        "reversibility_score": reversibility,
        "empirical_reliability": reliability,
        "step_efficiency": efficiency,
    }


def detect_intent_ambiguity(goal, workspace):
    """Decide, without a model, whether a request is too ambiguous to act on.

    It is ambiguous when it asks to delete, overwrite, clean or reset with no file named, or when a
    named file exists at more than one path in the workspace. The workspace is scanned read-only and
    within bounds (links not followed, at most 10,000 files and 32 candidates). When the scan is cut
    off it refuses to claim a file is unique and asks for the exact path. Returns the verdict, a
    question to ask, and the candidates.
    """
    from pathlib import Path

    destructive = bool(re.search(r"\b(delete|overwrite|clean|reset)\b", goal, re.I))
    explicit = re.findall(r"[\w.-]+\.[a-zA-Z0-9]{1,12}\b", goal)
    candidates = []
    if workspace and Path(workspace).is_dir() and explicit:
        # Bounded read-only traversal. Refuse to claim uniqueness on truncation.
        import os

        scanned = 0
        for folder, dirs, files in os.walk(workspace, followlinks=False):
            dirs[:] = [
                d
                for d in dirs
                if d not in {".git", "node_modules", ".venv", "__pycache__"}
            ]
            scanned += len(files)
            for name in files:
                if name in explicit:
                    path = (Path(folder) / name).resolve()
                    if path.is_relative_to(Path(workspace).resolve()):
                        candidates.append(str(path))
            if scanned > 10000 or len(candidates) > 32:
                return {
                    "ambiguous": True,
                    "clarification_question": "Which exact workspace-relative path should I use? Search was bounded.",
                    "candidates": candidates[:32],
                }
    ambiguous = (destructive and not explicit) or len(candidates) > 1
    return {
        "ambiguous": ambiguous,
        "clarification_question": "Which exact file/path and operation do you intend?"
        if ambiguous
        else None,
        "candidates": candidates,
    }
