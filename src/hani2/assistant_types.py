"""The two types of Assistant a study can run.

* **Copilot** (``copilot``, the default): a full negotiation support system. It chats, and it can
  also fill and send offers, highlight and annotate the screen, change the layout, show its own
  panels, add, read and use tools, restyle the interface and more (each ability an admin grant,
  see :mod:`hani2.support_agent.capabilities`). The participant's screen has every view and every
  tool the study offers.
* **Advisor** (``advisor``): an AI assistant the participant talks to and nothing else. It answers
  the participant's messages and may speak up on its own, with text, pictures, charts, questions
  with answer buttons, and notifications. It never touches the interface. The screen is fixed:
  the negotiation history with the offer area under it on one side, and the scenario information
  (Preferences, Scenario Info and, when the study offers it, My Results) above the Advisor's chat
  on the other. The participant cannot change the arrangement, and no other tool is offered.

A study (or its project) picks one with ``assistant_type`` in study.yaml / project.yaml, which
``HANI2_ASSISTANT_TYPE`` (``hani2 --assistant-type``) overrides. A study runs only Assistants of
its type: an Advisor is a subclass of :class:`hani2.assistant.Advisor`, every other Assistant is a
Copilot. An Assistant of the other type is refused with a clear error (never replaced by another
one). A hosted Assistant (``remote:…``) takes the study's type: in an Advisor study it is offered
only the Advisor's functions.
"""

from __future__ import annotations

from typing import Any

from hani2 import projects

__all__ = [
    "COPILOT", "ADVISOR", "ASSISTANT_TYPES", "LABELS", "DESCRIPTIONS", "ENV_VAR", "ADVISOR_VIEW", "ADVISOR_TOOLS",
    "normalise", "valid", "study_assistant_type", "class_type", "mismatch", "label", "spec_type", "fits",
]

COPILOT = "copilot"
ADVISOR = "advisor"
ASSISTANT_TYPES = (COPILOT, ADVISOR)
#: what the console and the docs call each type
LABELS = {COPILOT: "Copilot", ADVISOR: "Advisor"}
DESCRIPTIONS = {
    COPILOT: "A full negotiation support system: it chats, and it can also act in the negotiation, "
             "shape the screen and use tools (as far as the admin grants)",
    ADVISOR: "An AI assistant the participant only talks to: messages (text, pictures, charts, questions) and "
             "notifications, on a fixed screen with the scenario information beside the chat",
}
ENV_VAR = "HANI2_ASSISTANT_TYPE"
#: the fixed layout view of an Advisor study (not one of the views a participant can pick)
ADVISOR_VIEW = "advisor"
#: the only tools on an Advisor's screen (each still only when the study offers it)
ADVISOR_TOOLS = ("Preferences", "Scenario Info", "My Results")
_ALIASES = {"copilot": COPILOT, "full": COPILOT, "workbench": COPILOT,
            "advisor": ADVISOR, "chat": ADVISOR, "simple": ADVISOR, "simplified": ADVISOR}


def normalise(value: Any, default: str = COPILOT) -> str:
    """``value`` as one of :data:`ASSISTANT_TYPES` (``full`` / ``chat`` / ``simple`` are accepted as aliases)."""
    v = str(value or "").strip().lower()
    return _ALIASES.get(v, default)


def valid(value: Any) -> bool:
    """Whether ``value`` names a type (blank: inherit)."""
    return value is None or str(value).strip() == "" or str(value).strip().lower() in _ALIASES


def study_assistant_type(ref: Any = projects._UNSET) -> str:
    """The Assistant type of a study: ``HANI2_ASSISTANT_TYPE``, else study.yaml, else project.yaml
    (``assistant_type``), else ``copilot``. A value that names no type fails closed: ``advisor``,
    the type that can do less (and the study's checks report the typo)."""
    raw = projects.setting("assistant_type", COPILOT, env=ENV_VAR, ref=ref)
    if not valid(raw):
        print(f"[hani2] ERROR: assistant_type {raw!r} names no Assistant type (copilot or advisor); "
              "running the study as advisor, the type that can do less")
        return ADVISOR
    return normalise(raw)


def class_type(klass: Any) -> str:
    """The type of an Assistant class: ``advisor`` for an :class:`~hani2.assistant.Advisor`
    subclass (or the adapter of a hosted Assistant made for an Advisor study), else ``copilot``. A
    class attribute alone does not make an Advisor."""
    from hani2.support_agent.runtime import Advisor

    if isinstance(klass, type) and issubclass(klass, Advisor):
        return ADVISOR
    if getattr(klass, "is_remote", False):
        return normalise(getattr(klass, "assistant_type", COPILOT))
    return COPILOT


def label(kind: str) -> str:
    return LABELS.get(normalise(kind), LABELS[COPILOT])


def mismatch(klass: Any, wanted: str, spec: str = "") -> str | None:
    """Why ``klass`` cannot run where ``wanted`` Assistants run (``None``: it can)."""
    have = class_type(klass)
    wanted = normalise(wanted)
    if have == wanted:
        return None
    name = spec or getattr(klass, "__name__", "the Assistant")
    if wanted == ADVISOR:
        return (f"{name} is a Copilot, but this study runs Advisors (assistant_type: advisor); "
                "use an Advisor subclass or switch the study to copilot")
    return (f"{name} is an Advisor, but this study runs Copilots (assistant_type: copilot); "
            "switch the study to advisor to run it")


def spec_type(spec: Any) -> str | None:
    """The type of the Assistant class ``spec`` names, ``None`` when that is not known without
    running it (a hosted Assistant takes the study's type; a class that cannot be imported)."""
    from hani2.hosting.protocol import is_remote_spec

    text = str(spec or "").strip()
    if not text or text.lower() in ("none", ":none") or is_remote_spec(text):
        return None
    try:
        from hani2.support_agent.runtime import load_class

        return class_type(load_class(text))
    except Exception:  # noqa: BLE001
        return None


def fits(spec: Any, wanted: str) -> bool:
    """Whether ``spec`` may run where ``wanted`` Assistants run (unknown types are let through: they
    fail loudly when loaded)."""
    t = spec_type(spec)
    return t is None or t == normalise(wanted)
