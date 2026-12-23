"""Opponent negotiators: names, groups and class resolution .

An *agent spec* is either a negotiator name / dotted path or a group token
starting with ``:`` (``:llm``, ``:template``, ``:negmas``, ``:hani``,
``:genius``, ``:notext``, ``:custom``, ``:pan``). A bare token that matches a
participant group file ``<results>/groups/<key>.json`` expands to that list.
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from negmas import ResponseType
from negmas.helpers import get_class
from negmas.negotiators import Negotiator
from negmas.outcomes.common import ExtendedOutcome
from negmas.sao import SAOResponse
from hani2.config import load_llm_settings, results_root

from negmas.sao import SAONegotiator, SAOState

try:
    from negmas_llm import HybridWithTextNegotiator as DefaultNegotiator
except ImportError:
    try:
        from negmas.sao import HybridNegotiator as DefaultNegotiator
    except ImportError:
        from negmas.sao import AspirationNegotiator as DefaultNegotiator

# Import LLM negotiators from negmas-llm
LLM_NEGOTIATORS = []
try:
    from negmas_llm import (
        LLMBoulwareTBNegotiator,
        LLMConcederTBNegotiator,
        LLMLinearTBNegotiator,
        LLMHybridNegotiator,
    )

    LLM_NEGOTIATORS = [
        "LLMHybridNegotiator",
        "LLMBoulwareTBNegotiator",
        "LLMConcederTBNegotiator",
        "LLMLinearTBNegotiator",
    ]
except ImportError:
    LLMBoulwareTBNegotiator = None
    LLMConcederTBNegotiator = None
    LLMLinearTBNegotiator = None
    LLMHybridNegotiator = None

# Import template-based negotiators from negmas-llm (*WithTextNegotiator)
TEMPLATE_BASED_NEGOTIATORS = []
try:
    from negmas_llm import (
        BoulwareWithTextNegotiator,
        ConcederWithTextNegotiator,
        LinearWithTextNegotiator,
        HybridWithTextNegotiator,
    )

    TEMPLATE_BASED_NEGOTIATORS = [
        "HybridWithTextNegotiator",
        "BoulwareWithTextNegotiator",
        "ConcederWithTextNegotiator",
        "LinearWithTextNegotiator",
    ]
except ImportError:
    BoulwareWithTextNegotiator = None
    ConcederWithTextNegotiator = None
    LinearWithTextNegotiator = None
    HybridWithTextNegotiator = None

FAST_MICRO_NEGOTIATOR = None
try:
    from negmas.sao import FastMiCRONegotiator

    _ = FastMiCRONegotiator

    FAST_MICRO_NEGOTIATOR = "FastMiCRONegotiator"
except ImportError:
    pass

from negmas.sao import all_negotiator_types

try:
    import negmas.genius.gnegotiators as gneg

    GENIUS_NEGOTITORS = [f"genius.{x}" for x in gneg.__all__]
except Exception:  # pragma: no cover
    GENIUS_NEGOTITORS = []
NEGMAS_NEGOTIATORS = [_.__name__ for _ in all_negotiator_types()]  # type: ignore
HANI_NEGOTIATORS = [
    "helpers.AverageTitForTat",
    "helpers.HardHeaded",
    "helpers.AgentK",
    "helpers.Atlas3",
    "helpers.CUHKAgent",
    "helpers.AgentGG",
]
LLM_NEGOTIATORS = [
    "LLMHybridNegotiator",
    "LLMBoulwareTBNegotiator",
    "LLMConcederTBNegotiator",
    "LLMLinearTBNegotiator",
]
TEMPLATE_BASED_NEGOTIATORS = [
    "HybridWithTextNegotiator",
    "BoulwareWithTextNegotiator",
    "ConcederWithTextNegotiator",
    "LinearWithTextNegotiator",
]

# Agent groups for command-line selection (use :group_name syntax)
AGENT_GROUPS = {
    ":llm": LLM_NEGOTIATORS,
    ":template": TEMPLATE_BASED_NEGOTIATORS,
    ":negmas": NEGMAS_NEGOTIATORS,
    ":classic": HANI_NEGOTIATORS,
    ":hani": HANI_NEGOTIATORS,  # older name of :classic
    ":genius": GENIUS_NEGOTITORS,
}

# --- HAN league agents (optional: ``pip install "hani2[han]"``) --------------
#: the HAN group kinds: suffix -> (han_agents.get_agents filter flag, description)
HAN_GROUP_KINDS = {
    "all": (None, "Every HAN {year} participant"),
    "qualified": ("qualified_only", "The qualified HAN {year} participants"),
    "finalists": ("finalists_only", "The HAN {year} finalists"),
    "winners": ("winners_only", "The HAN {year} winners"),
}
#: group key (``han2026-finalists``) -> description; filled by :func:`han_groups`
HAN_GROUP_DESCRIPTIONS: dict[str, str] = {}


def han_years() -> list[int]:
    """The competition years the installed ``han-agents`` package covers
    (``[]`` when it is not installed)."""
    try:
        from han_agents import registry
    except Exception:  # noqa: BLE001 — optional dependency
        return []
    years = set()
    for k in getattr(registry, "_REGISTRY", {}) or {}:
        y = str(k).split("|", 1)[0]
        if y.isdigit():
            years.add(int(y))
    return sorted(years)


def han_groups() -> dict[str, list[str]]:
    """``{":han<year>-all" | "-qualified" | "-finalists" | "-winners": [dotted class paths]}``
    for every year of the installed ``han-agents`` package; ``{}`` without it.
    Only the paths are listed: nothing is imported until an agent is picked."""
    years = han_years()
    if not years:
        return {}
    try:
        from han_agents import get_agents
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, list[str]] = {}
    for year in years:
        for kind, (flag, desc) in HAN_GROUP_KINDS.items():
            try:
                specs = get_agents(year, **({flag: True} if flag else {}))
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ han-agents: could not list the {kind} agents of {year} ({e}).")
                continue
            key = f"han{year}-{kind}"
            out[":" + key] = [str(x) for x in specs]
            HAN_GROUP_DESCRIPTIONS[key] = desc.format(year=year)
    return out


AGENT_GROUPS.update(han_groups())


def resolve_han_group(year: int, kind: str) -> list[str]:
    """The agents of ``:han<year>-<kind>``: the current year (``han.current_year``) from its
    submissions (see :mod:`hani2.han_submissions`), any other year from ``han-agents``;
    ``[]`` (with a message) when no source covers the year."""
    from hani2 import han_submissions

    src = han_submissions.source_of(year)
    if src == han_submissions.SOURCE_SUBMISSIONS:
        return han_submissions.group_specs(year, kind)
    if src == han_submissions.SOURCE_PACKAGE:
        return list(AGENT_GROUPS.get(f":han{year}-{kind}", []))
    print(f"⚠️ :han{year}-{kind}: no agents for {year} ({han_submissions.coverage_text()}).")
    return []


def han_group_keys() -> list[str]:
    """The ``han<year>-<set>`` keys some source covers (``han-agents`` years and the current year)."""
    from hani2 import han_submissions

    years = set(han_years())
    cy = han_submissions.current_year()
    if cy is not None:
        years.add(cy)
    return [f"han{y}-{k}" for y in sorted(years) for k in HAN_GROUP_KINDS]


def han_group_description(key: str) -> str:
    from hani2 import han_submissions, study_modes

    ht = study_modes.han_token(key)
    if ht is None:
        return ""
    desc = HAN_GROUP_KINDS[ht[1]][1].format(year=ht[0])
    if han_submissions.source_of(ht[0]) == han_submissions.SOURCE_SUBMISSIONS:
        return desc + " (from the submissions)"
    return desc if han_submissions.source_of(ht[0]) else ""

# Boulware/Linear/Conceder/Hybrid with NO text component. Bare names
# resolve via negmas.sao in get_agent_type().
NOTEXT_NEGOTIATORS = [
    "BoulwareTBNegotiator",
    "ConcederTBNegotiator",
    "LinearTBNegotiator",
    "HybridNegotiator",
]


# --- Selectable agent groups -------------------------------------------------
# Used by the launch option (--opponents / HANI2_OPPONENTS), and per browser session
# via the ?opponents= (old: ?agents=) / ?group= query args (so the HAN "playground" link and an
# admin launcher can pick the opponent pool without restarting the server).
#
# The server stays a STANDALONE tool: it resolves its own built-in group tokens
# (:llm/:template/:negmas/:hani/:genius/:pan/:notext/:custom and, with han-agents,
# :han<year>-all/-qualified/-finalists/-winners) itself, and for
# "participant" groups it only ever READS a JSON list file that an external
# tool may drop into DB_PATH/groups/<key>.json. It never calls another service
# or reads a competition database.

def _code_base(env_name: str, server_default: str) -> Path:
    """Resolve a per-machine code-base directory from an env var, falling
    back to the SERVER default (deliberately not the local dev layout, so an
    unset var on the server just works). Set HANI2_CODE_BASE / SCMLWEB_CODE_BASE
    per machine (e.g. ~/code/projects/hani, ~/code/sites/scmlweb locally)."""
    raw = os.environ.get(env_name, "").strip()
    return Path(raw).expanduser() if raw else Path(server_default).expanduser()


def _pan_search_paths() -> list:
    """Directories where pan.py might live. pan.py is a scmlweb artifact whose
    location differs per machine, so it's derived from HANI2_CODE_BASE /
    SCMLWEB_CODE_BASE (server defaults: ~/hani and ~/scmlweb). cwd is kept as a
    last-resort convenience."""
    hani_base = _code_base("HANI2_CODE_BASE", "~/hani2") if os.environ.get("HANI2_CODE_BASE") else _code_base("HANI_CODE_BASE", "~/hani")
    scml_base = _code_base("SCMLWEB_CODE_BASE", "~/scmlweb")
    return [hani_base, scml_base / "python", Path.cwd(), Path.cwd() / "python"]


def _import_pan():
    """Import pan.py (the personality-adjusted PAN pool) from the per-machine
    code bases, or return None when it isn't present — the server stays usable
    standalone without it."""
    import sys as _sys

    for p in _pan_search_paths():
        sp = str(p)
        if (p / "pan.py").exists() and sp not in _sys.path:
            _sys.path.insert(0, sp)
            break
    try:
        import pan as _pan  # type: ignore

        return _pan
    except Exception as e:
        print(f"⚠️ pan.py not importable for the :pan group ({e}).")
        return None


def _pan_group_specs() -> list:
    """The PAN pool (HSHP/HSLP/LSHP/LSLP) as importable 'pan.<ClassName>'
    strings, or [] when pan.py is unavailable. The classes are exposed as
    pan-module globals, so 'pan.<name>' is the reliable import path (their
    __module__ can be 'abc' from the dynamic type() creation)."""
    pan = _import_pan()
    if pan is None:
        return []
    out = []
    for bucket in ("HSHP", "HSLP", "LSHP", "LSLP"):
        for cls in getattr(pan, bucket, None) or []:
            name = getattr(cls, "__name__", "") or ""
            if name:
                out.append(f"pan.{name}")
    return out


def _read_group_file(key: str) -> "list[str] | None":
    """The members of the opponent group file ``<key>.json`` (``None``: no file).

    Looked up, first hit wins, in the study's results folder (``<results>/groups/``,
    where an outside system drops its files), the study folder, the project folder
    and the settings folder (see :mod:`hani2.groups`). Two accepted shapes::

      ["spec", ...]
      {"syspath": ["/abs/dir", ...], "agents": ["spec", ...]}

    The ``syspath`` dirs are added to ``sys.path`` so the dotted specs
    (``<pkg>.<module>.<Class>``) import."""
    from hani2 import groups

    try:
        g = groups.find_file(groups.OPPONENT, key)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ Could not read agent group file for '{key}': {e}")
        return None
    return list(g.members) if g is not None else None


def _resolve_builtin(token: str) -> list:
    """A built-in group token (``:llm``, ``:pan``, …) → its specs (``[]`` when unknown)."""
    low = token.strip().lower()
    from hani2.study_modes import han_token

    ht = han_token(low)
    if ht is not None and low.startswith(":"):
        return resolve_han_group(*ht)
    if low == ":pan":
        return _pan_group_specs()
    if low == ":notext":
        return list(NOTEXT_NEGOTIATORS)
    if low == ":custom":
        raw = os.environ.get("HANI2_CUSTOM_AGENTS") or os.environ.get("HANI_CUSTOM_AGENTS", "")
        return _expand_agent_items([s for s in raw.split(",") if s.strip()])
    if low in AGENT_GROUPS:
        return list(AGENT_GROUPS[low])
    avail = ", ".join(list(AGENT_GROUPS) + [":pan", ":notext", ":custom"])
    print(f"⚠️ Unknown agent group '{token}'. Available: {avail}")
    return []


def _builtin_known(token: str) -> bool:
    low = token.strip().lower()
    from hani2.study_modes import han_token

    if han_token(low) is not None and low.startswith(":"):
        return True  # resolved (or reported as covered by no source) by resolve_han_group
    return low in AGENT_GROUPS or low in (":pan", ":notext", ":custom")


def opponent_lookup(name: str, explicit: bool):
    """The :mod:`hani2.composition` lookup of opponent groups: a group file
    ``<key>.json`` (results, study, project, settings folders; names are
    case-insensitive), else — for ``@key`` / ``:key`` only — the built-in group
    (``:llm``, ``:template``, ``:pan``, …)."""
    fromfile = _read_group_file_full(name)
    if fromfile is not None:
        return fromfile
    if explicit and _builtin_known(":" + name):
        return name.strip().lower(), _resolve_builtin(":" + name), True
    return None


def _read_group_file_full(key: str):
    from hani2 import groups

    try:
        g = groups.find_file(groups.OPPONENT, key)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ Could not read agent group file for '{key}': {e}")
        return None
    return (g.key, list(g.members)) if g is not None else None


def _resolve_agent_token(item) -> list:
    """Resolve ONE agent-list item to a list of agent specs:
      - '@key' / ':key' -> a group file <key>.json (results, study, project,
                  settings folders), else the built-in group (:llm, :template, :pan, …)
      - a bare key with a group file             -> that group
      - anything else                            -> a single literal agent
        spec (class name / dotted path), returned unchanged.
    Groups may contain other groups; cycles are reported and broken."""
    return _expand_agent_items([item])


def _expand_agent_items(items) -> list:
    """Expand a list of agent-list items (group tokens + literals) into a
    flat, de-duplicated, order-preserving list of agent specs."""
    from hani2.composition import expand_entries
    from hani2.hosting.protocol import normalise_spec

    # a hosted opponent given as a mapping ({url, token_env} or {name}) becomes its string spec
    return expand_entries([normalise_spec(x) for x in list(items or [])], opponent_lookup, label="opponent group")


def resolve_agent_group(key: str) -> list:
    """Resolve a GROUP key (from ?group=...) to agent specs. Accepts a
    built-in token (':template', ':pan', …) or a participant group-file
    key ('official', 'winners', …). Returns [] for an unknown/empty group."""
    if not key:
        return []
    k = key.strip()
    name = k.lstrip(":@")
    if _read_group_file_full(name) is not None:
        return _expand_agent_items(["@" + name])
    return _expand_agent_items([":" + name.lower()])


def _prime_group_syspaths() -> None:
    """Add the ``syspath`` dirs of EVERY group file (opponent and Assistant
    groups, along the study's search folders) to sys.path.

    A dotted spec (``a<id>.<module>.<Class>``) can reach ``get_class()`` in a
    process that never resolved that group (an admin-picked opponent, the
    playground opened without ``?group=``); priming every group file's syspath
    makes specs resolve however the session reached them. Silent on error."""
    try:
        from hani2 import groups

        groups.prime_syspaths()
    except Exception:
        pass
    try:
        from hani2 import han_submissions

        han_submissions.prime_syspaths()
    except Exception:
        pass


def client_spec_allowed(spec: str) -> bool:
    """Whether a spec typed by a browser (URL or opponent picker) may be loaded for a non-admin:
    never ``file:`` (that would make the server execute a .py file of the visitor's choosing) and never
    a hosted agent's address (``remote+https://…``: the server would call a host of the visitor's
    choosing); a registered ``remote:<name>`` is fine."""
    from hani2.hosting.protocol import is_direct_address

    s = str(spec).strip()
    return not s.lower().startswith("file:") and not is_direct_address(s)


def session_agent_override(args: dict[str, Any] | None, *, allow_files: bool = True,
                           allow_specs: bool = True) -> "list | None":
    """Per-session opponent-pool override from the query string: ``?opponents=``
    (csv of specs/tokens; ``?agents=`` is the old name) takes precedence over
    ``?group=<key>``. ``allow_files=False`` drops ``file:`` specs from the URL;
    ``allow_specs=False`` ignores ``?opponents=`` / ``?agents=`` altogether (non-admins),
    leaving only ``?group=``."""
    args = args or {}

    def _val(name):
        v = args.get(name)
        if v is None:
            return None
        v = v[0] if isinstance(v, (list, tuple)) else v
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        return str(v).strip()

    agents = (_val("opponents") or _val("agents")) if allow_specs else None
    if agents:
        items = [s for s in agents.split(",") if s.strip()]
        if not allow_files:
            items = [s for s in items if client_spec_allowed(s)]
        specs = _expand_agent_items(items)
        if specs:
            return specs
    group = _val("group")
    if group:
        specs = resolve_agent_group(group)
        if specs:
            return specs
        print(f"⚠️ Agent group '{group}' resolved to no agents; ignoring override.")
    return None


def get_agent_type(x: Negotiator | str | None) -> Negotiator:
    from hani2.hosting.protocol import is_remote_spec

    if is_remote_spec(x):  # a self-hosted opponent: an adapter class bound to its address
        from hani2.hosting.opponent import remote_opponent_class

        return remote_opponent_class(x)  # type: ignore[return-value]
    # Handle file: prefix for loading classes from Python files
    if isinstance(x, str) and x.startswith("file:"):
        # Format: file:path/to/filename.ClassName
        # Examples:
        #   file:mynegotiator.MyNegotiator -> load MyNegotiator from mynegotiator.py (relative)
        #   file:a/b/c.MyClass -> load MyClass from a/b/c.py (relative with /, cross-platform)
        #   file:a\b\c.MyClass -> load MyClass from a\b\c.py (relative with \, Windows)
        #   file:/absolute/path/neg.MyClass -> load MyClass from /absolute/path/neg.py (absolute Unix)
        #   file:C:/path/neg.MyClass -> load MyClass from C:/path/neg.py (absolute Windows with /)
        #   file:C:\path\neg.MyClass -> load MyClass from C:\path\neg.py (absolute Windows with \)
        # Separators: / (cross-platform, recommended) or \ (Windows)
        import importlib.util
        import sys
        from pathlib import Path

        file_spec = x[5:]  # Remove "file:" prefix

        # Split by last dot to get class name
        parts = file_spec.rsplit(".", 1)
        if len(parts) != 2:
            raise ValueError(
                f"Invalid file: format. Expected 'file:path/to/filename.ClassName', got '{x}'"
            )

        path_str, classname = parts

        # Check if path is absolute or relative
        # Absolute paths: start with / (Unix/Mac) or have drive letter (Windows: C:/ or C:\)
        path_obj = Path(path_str)
        is_absolute_path = path_obj.is_absolute() or (
            len(path_str) > 1 and path_str[1] == ":"
        )

        # Construct the filepath - Path handles both / and \ automatically
        if is_absolute_path:
            # Absolute path - use as-is
            filepath = Path(path_str + ".py")
        else:
            # Relative path - resolve from current working directory
            # Path() automatically handles both / and \ separators
            filepath = Path.cwd() / f"{path_str}.py"

        if not filepath.exists():
            raise FileNotFoundError(f"Could not find {filepath}")

        # Use a unique module name based on the full path to avoid conflicts
        # Replace path separators with dots for module name
        if filepath.is_absolute():
            # For absolute paths, create a unique module name from the full path
            module_name = (
                str(filepath.resolve().with_suffix(""))
                .replace("/", ".")
                .replace("\\", ".")
                .replace(":", "_")
            )
        else:
            module_name = path_str.replace("/", ".").replace("\\", ".")

        # Load module from file
        spec = importlib.util.spec_from_file_location(module_name, filepath)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load module from {filepath}")

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        # Get class from module
        if not hasattr(module, classname):
            raise AttributeError(f"Module {module_name} has no class {classname}")

        return getattr(module, classname)

    # Handle LLM negotiators from negmas-llm
    if isinstance(x, str) and x.startswith("LLM"):
        if x == "LLMHybridNegotiator" and LLMHybridNegotiator:
            return LLMHybridNegotiator
        elif x == "LLMBoulwareTBNegotiator" and LLMBoulwareTBNegotiator:
            return LLMBoulwareTBNegotiator
        elif x == "LLMConcederTBNegotiator" and LLMConcederTBNegotiator:
            return LLMConcederTBNegotiator
        elif x == "LLMLinearTBNegotiator" and LLMLinearTBNegotiator:
            return LLMLinearTBNegotiator
    # Handle template-based negotiators from negmas-llm (*WithTextNegotiator)
    if isinstance(x, str) and x.endswith("WithTextNegotiator"):
        if x == "HybridWithTextNegotiator" and HybridWithTextNegotiator:
            return HybridWithTextNegotiator
        elif x == "BoulwareWithTextNegotiator" and BoulwareWithTextNegotiator:
            return BoulwareWithTextNegotiator
        elif x == "ConcederWithTextNegotiator" and ConcederWithTextNegotiator:
            return ConcederWithTextNegotiator
        elif x == "LinearWithTextNegotiator" and LinearWithTextNegotiator:
            return LinearWithTextNegotiator
    if isinstance(x, str) and "." not in x:
        x = f"negmas.sao.{x}"
    if isinstance(x, str) and x.startswith("helpers."):
        x = x[len("helpers.") :]
        x = f"hani2.helpers.negotiators.{x}"
    if isinstance(x, str) and x.startswith("genius."):
        x = x[len("genius.") :]
        x = f"negmas.genius.gnegotiators.{x}"
    return get_class(x)  # type: ignore


def _is_llm_negotiator_class(klass) -> bool:
    """True if ``klass`` is an LLM-backed negotiator (a subclass of
    negmas-llm's ``LLMNegotiator``, which includes ``OllamaNegotiator``
    and the Prolific practice opponents defined in ``pan.py``).

    Used so make_mechanism injects the configured model into LLM
    opponents whose *type string* does not start with the ``"LLM"``
    prefix the settings UI uses -- e.g. ``pan.PAHSHP0Negotiator``. Those
    otherwise fall back to negmas-llm's hard-coded default model
    (``smollm2:135m``), which is far too small to emit valid offers and
    breaks the negotiation on its first step.
    """
    try:
        from negmas_llm import LLMNegotiator  # type: ignore
    except Exception:
        return False
    return isinstance(klass, type) and issubclass(klass, LLMNegotiator)


def _is_llm_meta_negotiator_class(klass) -> bool:
    """True if ``klass`` subclasses negmas-llm's ``LLMMetaNegotiator`` -- the
    base most HAN LLM submissions use to wrap a numeric core with an LLM
    message layer. These are NOT ``LLMNegotiator`` subclasses, so make_mechanism
    handles their model injection separately (see the elif there)."""
    try:
        from negmas_llm.meta import LLMMetaNegotiator  # type: ignore
    except Exception:
        return False
    return isinstance(klass, type) and issubclass(klass, LLMMetaNegotiator)


def _ctor_accepts(klass, param: str) -> bool:
    """True if ``klass.__init__`` declares an explicit keyword ``param`` (a
    named parameter, not merely ``**kwargs``). Used so we only inject an LLM
    setting the constructor can actually receive; injecting a name the agent
    also passes to ``super().__init__`` via ``**kwargs`` would be a
    duplicate-keyword ``TypeError``."""
    try:
        sig = inspect.signature(klass.__init__)
    except (TypeError, ValueError):
        return False
    p = sig.parameters.get(param)
    return p is not None and p.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def _agent_caller(base: type) -> Callable[[Any, SAOState, str | None], SAOResponse | None]:
    """How to call ``base.__call__`` with a state and a destination.

    negmas passes both by keyword and, when that fails, only the state. So an agent may be declared
    ``(self, state, dest=None)``, ``(self, state, **kwargs)`` or ``(self, state)``. A second argument
    with another name gets the destination by position. The form is chosen from the signature, never by
    trying one and catching the error: that would run an agent that fails inside its own code twice.
    """
    call = base.__call__
    try:
        params = list(inspect.signature(call).parameters.values())[1:]  # without self
    except (TypeError, ValueError):
        return lambda agent, state, dest: call(agent, state=state, dest=dest)
    P = inspect.Parameter
    by_name = {p.name for p in params if p.kind in (P.POSITIONAL_OR_KEYWORD, P.KEYWORD_ONLY)}
    n_slots = sum(p.kind in (P.POSITIONAL_ONLY, P.POSITIONAL_OR_KEYWORD) for p in params)
    var_args = any(p.kind is P.VAR_POSITIONAL for p in params)
    var_kwargs = any(p.kind is P.VAR_KEYWORD for p in params)
    state_by_name = "state" in by_name or (var_kwargs and not n_slots)
    if "dest" in by_name or var_kwargs:
        if state_by_name:
            return lambda agent, state, dest: call(agent, state=state, dest=dest)
        return lambda agent, state, dest: call(agent, state, dest=dest)
    if n_slots > 1 or var_args:
        return lambda agent, state, dest: call(agent, state, dest)
    if state_by_name:
        return lambda agent, state, dest: call(agent, state=state)
    return lambda agent, state, dest: call(agent, state)


def _text_as_data(response: SAOResponse | None) -> SAOResponse | None:
    """``response`` with a plain-string ``data`` turned into ``{"text": ...}``.

    negmas runs an agent that returns ``SAOResponse(..., data="Hello")``, but its ``full_trace`` (which
    HANI2 reads after every step) needs a dict. The response type and the offer never change."""
    if response is None:
        return None
    outcome, data = response.outcome, response.data
    if isinstance(outcome, ExtendedOutcome) and isinstance(outcome.data, str):
        # negmas takes the data of an extended offer instead of the response's
        outcome = ExtendedOutcome(outcome.outcome, outcome.outcome_space, {"text": outcome.data} if outcome.data else None)
    if isinstance(data, str):
        data = {"text": data} if data else None
    if outcome is response.outcome and data is response.data:
        return response
    return SAOResponse(response.response, outcome, data)


# Cache of "no-accept-None" subclasses keyed by the original agent class, so we
# build one wrapper per base type rather than one per negotiator instance.
_NO_ACCEPT_NONE_CLASSES: dict[type, type] = {}


def no_accept_none_class(base: type) -> type:
    """Return a subclass of ``base`` that forbids accepting a *None* offer.

    Any agent (not just pan.py's) can decide to ACCEPT on a turn where there is
    no offer on the table (e.g. its opening move, or after the opponent sent a
    text-only / None offer). negmas' SAOMechanism treats an ACCEPT of a None
    offer as a hard break (agreement=None), which kills the negotiation. We do
    NOT want to forbid accepting real offers -- only the meaningless accept of
    a None offer. So we wrap the agent's ``__call__``: if it returns
    ACCEPT_OFFER while ``state.current_offer is None``, downgrade it to a
    REJECT_OFFER with no counter (preserving any text/data), which -- with the
    mechanism's ``end_on_no_response=False`` -- simply passes the (empty) turn
    to the human and lets the agent act normally next step.
    """
    wrapped = _NO_ACCEPT_NONE_CLASSES.get(base)
    if wrapped is not None:
        return wrapped

    call = _agent_caller(base)

    def __call__(self, state: SAOState, dest: str | None = None) -> SAOResponse | None:
        response = _text_as_data(call(self, state, dest))
        if response is None:
            return None  # negmas ends the negotiation as timed out
        if (
            response.response == ResponseType.ACCEPT_OFFER
            and state.current_offer is None
        ):
            return SAOResponse(ResponseType.REJECT_OFFER, None, response.data)
        return response

    # Construct via the base's metaclass so any custom metaclass stays happy.
    meta = type(base)
    wrapped = meta(
        f"NoAcceptNone_{base.__name__}", (base,), {"__call__": __call__}
    )
    _NO_ACCEPT_NONE_CLASSES[base] = wrapped
    return wrapped


# Cache of "no-end" subclasses keyed by the original agent class (one wrapper
# per base type), parallel to _NO_ACCEPT_NONE_CLASSES.
_NO_END_CLASSES: dict[type, type] = {}


def no_end_class(base: type) -> type:
    """Return a subclass of ``base`` that never ends the negotiation itself.

    Any agent (e.g. the LLM-backed pan.py practice opponents) can return
    END_NEGOTIATION -- for an LLM that simply means it emitted
    ``"response_type": "end"`` (see negmas_llm's response map). negmas' mechanism
    then stops with ``agreement=None``. We want the agent to be able to walk away
    in a *real* negotiation, but NOT in a Prolific *practice* round, where the
    participant is still learning the interface and an agent that quits leaves
    them with a confusing no-deal outcome. So we wrap the agent's ``__call__``:
    an END_NEGOTIATION is downgraded to a plain REJECT_OFFER (no counter,
    preserving any text/data), which keeps the round going. Apply this ONLY to
    practice rounds; counted/normal negotiations keep the unwrapped class.
    """
    wrapped = _NO_END_CLASSES.get(base)
    if wrapped is not None:
        return wrapped

    call = _agent_caller(base)

    def __call__(self, state: SAOState, dest: str | None = None) -> SAOResponse | None:
        response = _text_as_data(call(self, state, dest))
        if response is None:
            return None
        if response.response == ResponseType.END_NEGOTIATION:
            return SAOResponse(ResponseType.REJECT_OFFER, None, response.data)
        return response

    meta = type(base)
    wrapped = meta(f"NoEnd_{base.__name__}", (base,), {"__call__": __call__})
    _NO_END_CLASSES[base] = wrapped
    return wrapped

# --------------------------------------------------------------------------- #
# hani2 additions                                                              #
# --------------------------------------------------------------------------- #
#: Default fallback pool: non-LLM negotiators that still talk, so a casual
#: visit never incurs LLM cost.
DEFAULT_POOL = list(TEMPLATE_BASED_NEGOTIATORS) or list(NOTEXT_NEGOTIATORS)

#: The groups offered in the admin "Opponents" settings.
SELECTABLE_GROUPS = {
    "llm": LLM_NEGOTIATORS,
    "template": TEMPLATE_BASED_NEGOTIATORS,
    "notext": NOTEXT_NEGOTIATORS,
    "negmas": NEGMAS_NEGOTIATORS,
    "classic": HANI_NEGOTIATORS,
    "genius": GENIUS_NEGOTITORS,
}


def expand_agents(items) -> list:
    """Public wrapper: expand group tokens / literals into agent specs."""
    if isinstance(items, str):
        items = [s for s in items.split(",") if s.strip()]
    return _expand_agent_items(list(items or []))


def short_name(spec: Any) -> str:
    from hani2.hosting.protocol import is_remote_spec, short_label

    if is_remote_spec(spec):
        return short_label(spec)
    name = spec if isinstance(spec, str) else getattr(spec, "__name__", str(spec))
    return str(name).split(":")[-1].split(".")[-1]


def make_agent(spec: Any, params: dict[str, Any] | None = None, practice: bool = False,
               verbose: bool = False, models: Any = None, purpose: str = "opponent", sequence: str = ""):
    """Instantiate an opponent from a spec, applying the safety wrappers
    and LLM model injection.

    An LLM opponent (a negmas-llm negotiator) gets the ``opponent`` model chain's entry (see
    :mod:`hani2.model_chain`; ``models`` is the session's :class:`~hani2.model_chain.SessionModels`,
    ``purpose`` another chain, e.g. ``assistant`` for an autopilot driver; ``sequence`` a named model
    sequence instead of the purpose's chain):
    its provider, model, sign-in and parameters. It keeps that entry for the negotiation."""
    params = dict(params or {})
    agent_class = get_agent_type(spec)
    is_llm_string = isinstance(spec, str) and spec.startswith("LLM")
    llm_res = None
    if is_llm_string or _is_llm_negotiator_class(agent_class) or _is_llm_meta_negotiator_class(agent_class):
        from hani2 import model_chain

        llm_res = models.get(purpose, sequence) if models is not None else model_chain.resolve(purpose, sequence=sequence)
        model = llm_res.model if llm_res.ok else load_llm_settings().get("model", "qwen3:4b-instruct")
        provider = llm_res.litellm_provider if llm_res.ok else load_llm_settings().get("provider", "ollama")
        if is_llm_string or _is_llm_negotiator_class(agent_class):
            params["model"] = model
            if is_llm_string or _ctor_accepts(agent_class, "provider"):
                params["provider"] = provider
        else:
            if _ctor_accepts(agent_class, "model"):
                params["model"] = model
            if _ctor_accepts(agent_class, "provider"):
                params["provider"] = provider
    agent_class = no_accept_none_class(agent_class)  # type: ignore
    if practice:
        agent_class = no_end_class(agent_class)
    agent = None
    if verbose:
        try:
            agent = agent_class(**params, verbose=True)
        except TypeError:
            agent = None
    if agent is None:
        agent = agent_class(**params)
    if llm_res is not None and llm_res.ok:
        apply_model(agent, llm_res)
    return agent


def apply_model(agent: Any, res: Any) -> None:
    """Point a negmas-llm negotiator (and any LLM layer it wraps) at a resolved chain entry:
    provider, model, sign-in (key, address, headers) and the entry's parameters."""
    from hani2 import model_chain

    try:
        kw = model_chain.litellm_kwargs(res)
    except Exception as e:  # noqa: BLE001
        print(f"[hani2] could not configure the opponent's model: {e}")
        return
    kw.pop("model", None)
    seen: set[int] = set()

    def _set(obj: Any, depth: int = 0) -> None:
        if obj is None or id(obj) in seen or depth > 3:
            return
        seen.add(id(obj))
        if getattr(res, "is_harness", False) and hasattr(obj, "use_ufun_tools"):
            # a harness takes no function schemas through litellm: the opponent reasons in text
            obj.use_ufun_tools = False
        if hasattr(obj, "llm_kwargs") and hasattr(obj, "provider") and hasattr(obj, "model"):
            obj.provider = res.litellm_provider
            obj.model = res.model
            extra = dict(kw)
            if "api_key" in extra and hasattr(obj, "api_key"):
                obj.api_key = extra.pop("api_key")
            if "api_base" in extra and hasattr(obj, "api_base"):
                obj.api_base = extra.pop("api_base")
            if extra.get("temperature") is not None and hasattr(obj, "temperature"):
                obj.temperature = extra.pop("temperature")
            for k in ("max_tokens", "num_predict", "max_completion_tokens"):
                if k in extra and hasattr(obj, "max_tokens"):
                    obj.max_tokens = extra.pop(k)
            if res.connection is not None:
                for k in model_chain._drop_for(res.connection, res.model):
                    extra[k] = None  # litellm leaves out parameters given as None
            obj.llm_kwargs = {**(obj.llm_kwargs or {}), **extra}
        for name in ("_llm", "llm", "_inner", "inner", "_base", "base_negotiator", "_negotiator"):
            child = getattr(obj, name, None)
            if child is not None and not isinstance(child, (str, int, float, dict, list)):
                _set(child, depth + 1)

    _set(agent)
