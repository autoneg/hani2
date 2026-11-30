"""The ``hani2`` command line."""

from __future__ import annotations

import os
import shutil
import threading
import time
import webbrowser
from pathlib import Path
from typing import Annotated, Optional

import typer

from hani2 import __version__

app = typer.Typer(add_completion=False, no_args_is_help=False, help="HANI2 — Human-Agent Negotiation Interface.")
experiment_app = typer.Typer(help="Create and inspect experiments (old name: an experiment is a study of the default project).")
project_app = typer.Typer(help="Create and inspect projects (long-lived programmes that own studies).")
study_app = typer.Typer(help="Create and inspect studies (one data collection of a project, with its own results).")
users_app = typer.Typer(help="Manage user accounts.")
replay_app = typer.Typer(help="Explore, replay and evaluate recorded negotiations (.hrec files).")
tools_app = typer.Typer(help="List, locate and create tools.")
scenario_app = typer.Typer(help="Write scenarios by hand: start from a template, check a folder.")
app.add_typer(experiment_app, name="experiment")
app.add_typer(project_app, name="project")
app.add_typer(study_app, name="study")
app.add_typer(users_app, name="users")
app.add_typer(replay_app, name="replay")
app.add_typer(tools_app, name="tools")
app.add_typer(scenario_app, name="scenario")
groups_app = typer.Typer(help="List opponent and Assistant groups (named pools).")
app.add_typer(groups_app, name="groups")
app.add_typer(__import__("hani2.cli_library", fromlist=["library_app"]).library_app, name="library")
app.add_typer(__import__("hani2.cli_questionnaires", fromlist=["x"]).questionnaire_app, name="questionnaire")
app.add_typer(__import__("hani2.cli_models", fromlist=["x"]).connections_app, name="connections")
app.add_typer(__import__("hani2.cli_models", fromlist=["x"]).models_app, name="models")
app.add_typer(__import__("hani2.cli_compose", fromlist=["compose_app"]).compose_app, name="compose")
app.add_typer(__import__("hani2.cli_ablation", fromlist=["x"]).ablation_app, name="ablation")
app.add_typer(__import__("hani2.cli_scores", fromlist=["x"]).scores_app, name="scores")
app.add_typer(__import__("hani2.cli_leaderboard", fromlist=["x"]).leaderboard_app, name="leaderboard")
app.add_typer(__import__("hani2.cli_hosted", fromlist=["x"]).hosted_app, name="hosted")
app.command("host-assistant")(__import__("hani2.cli_hosted", fromlist=["x"]).host_assistant)
app.command("host-opponent")(__import__("hani2.cli_hosted", fromlist=["x"]).host_opponent)


def _open_when_ready(url: str) -> None:
    def _run():
        import urllib.request

        for _ in range(120):
            try:
                urllib.request.urlopen(url.split("?")[0].rstrip("/") + "/api/config", timeout=1)
                webbrowser.open(url)
                return
            except Exception:
                time.sleep(0.5)

    threading.Thread(target=_run, daemon=True).start()


def _serve(host: str, port: int, open_path: str | None, reload: bool = False, log_level: str = "info") -> None:
    import uvicorn

    from hani2.config import settings_dir

    if not (settings_dir() / "env.json").exists():
        from hani2 import setup as _setup

        _setup.run_setup(force=False, quiet=True)
    url_host = "localhost" if host in ("0.0.0.0", "127.0.0.1", "::") else host
    typer.secho(f"\n  HANI2 {__version__}", bold=True)
    typer.echo(f"  App         http://{url_host}:{port}/app")
    typer.echo(f"  Playground  http://{url_host}:{port}/play")
    typer.echo(f"  Admin       http://{url_host}:{port}/admin")
    typer.echo(f"  Settings    {settings_dir()}\n")
    if open_path is not None:
        _open_when_ready(f"http://{url_host}:{port}{open_path}")
    from hani2.auth import BIND_HOST_ENV_VAR

    os.environ[BIND_HOST_ENV_VAR] = host  # the server refuses default admin passwords off loopback
    uvicorn.run("hani2.server:app", host=host, port=port, reload=reload, log_level=log_level, workers=1)


def _apply_assistant_choice(value: Optional[str]) -> None:
    """Turn ``--assistant`` into environment overrides for the server
    (``HANI2_ASSISTANT`` / ``HANI2_ASSISTANT_CLASS``; the old names
    ``HANI2_SUPPORT_AGENT`` / ``HANI2_SUPPORT_AGENT_CLASS`` are set too)."""
    if not value:
        return
    from hani2.support_agent.settings import parse_assistant_choice

    try:
        mode, klass = parse_assistant_choice(value)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--assistant") from None
    os.environ["HANI2_ASSISTANT"] = os.environ["HANI2_SUPPORT_AGENT"] = mode
    if klass:
        if ".py:" in klass:
            path, _, attr = klass.rpartition(":")
            klass = f"{Path(path).expanduser().resolve()}:{attr}"
        _check_assistant_class(klass)
        os.environ["HANI2_ASSISTANT_CLASS"] = os.environ["HANI2_SUPPORT_AGENT_CLASS"] = klass


_apply_support_agent_choice = _apply_assistant_choice  # old name


def _assistant_option(new: Optional[str], old: Optional[str]) -> Optional[str]:
    """``--assistant``, else its old name ``--support-agent``."""
    if old and not new:
        typer.echo("note: --support-agent is now --assistant", err=True)
    return new or old


def _check_tools(value: str) -> str:
    """Load every tool class now (fail early) and return the list with file
    paths made absolute."""
    from hani2.tools.registry import import_tool

    from hani2.tools.registry import is_tool_path, load_tool_file

    out = []
    for spec in [x.strip() for x in value.split(",") if x.strip()]:
        if is_tool_path(spec):  # a tools folder or a .py file: load every tool in it
            path = Path(spec).expanduser().resolve()
            if not path.exists():
                raise typer.BadParameter(f"{spec!r} does not exist", param_hint="--tools")
            for f in [path] if path.is_file() else sorted(path.glob("*.py")):
                try:
                    load_tool_file(f)
                except Exception as e:  # noqa: BLE001
                    raise typer.BadParameter(f"cannot load tools from {f}: {e}", param_hint="--tools") from None
            out.append(str(path))
            continue
        if ".py:" in spec:
            path, _, attr = spec.rpartition(":")
            spec = f"{Path(path).expanduser().resolve()}:{attr}"
        try:
            import_tool(spec)
        except Exception as e:  # noqa: BLE001
            raise typer.BadParameter(f"cannot load tool {spec!r}: {e}", param_hint="--tools") from None
        out.append(spec)
    return ",".join(out)


def _check_opponents(value: str) -> None:
    """Fail early when the opponent list resolves to no negotiator."""
    from hani2.agents import expand_agents

    try:
        pool = expand_agents(value)
    except Exception as e:  # noqa: BLE001
        raise typer.BadParameter(f"cannot read {value!r}: {e}", param_hint="--opponents") from None
    if not pool:
        raise typer.BadParameter(f"{value!r} names no opponent agent", param_hint="--opponents")


def _check_assistant_class(klass: str) -> None:
    from hani2.support_agent.runtime import Assistant, load_assistant_class, load_class

    try:
        from hani2.hosting.protocol import is_remote_spec

        cls = load_assistant_class(klass) if is_remote_spec(klass) else load_class(klass)
    except Exception as e:  # noqa: BLE001
        raise typer.BadParameter(f"cannot load {klass!r}: {e}", param_hint="--assistant") from None
    if not (isinstance(cls, type) and issubclass(cls, Assistant)):
        raise typer.BadParameter(f"{klass!r} is not an Assistant (SupportAgent) subclass", param_hint="--assistant")


_check_support_agent_class = _check_assistant_class  # old name


def _apply_assistant_type(value: Optional[str], assistant: Optional[str]) -> None:
    """``--assistant-type`` (copilot | advisor) into ``HANI2_ASSISTANT_TYPE``; without it, an
    ``--assistant`` class that is an Advisor sets ``advisor`` (so ``hani2 --assistant my.py:MyAdvisor``
    just works)."""
    from hani2 import assistant_types

    if value:
        if not assistant_types.valid(value):
            raise typer.BadParameter(f"{value!r}: use copilot or advisor", param_hint="--assistant-type")
        os.environ[assistant_types.ENV_VAR] = assistant_types.normalise(value)
        return
    from hani2.support_agent.settings import parse_assistant_choice

    try:
        _, klass = parse_assistant_choice(assistant) if assistant else ("", None)
    except ValueError:
        return
    if klass and assistant_types.spec_type(os.environ.get("HANI2_ASSISTANT_CLASS") or klass) == assistant_types.ADVISOR:
        os.environ[assistant_types.ENV_VAR] = assistant_types.ADVISOR


def _check_assistants(value: str) -> str:
    """Fail early when the Assistant pool is empty or a member does not load;
    returns the list with file paths made absolute."""
    from hani2 import groups

    items = []
    for spec in [x.strip() for x in value.split(",") if x.strip()]:
        if ".py:" in spec:
            path, _, attr = spec.rpartition(":")
            spec = f"{Path(path).expanduser().resolve()}:{attr}"
        items.append(spec)
    pool = groups.expand_assistants(items)
    if not pool:
        raise typer.BadParameter(f"{value!r} names no Assistant", param_hint="--assistants")
    from hani2.support_agent.runtime import AssistantLoadError, load_assistant_class

    from hani2.assignment import is_no_assistant

    for spec in pool:
        if is_no_assistant(spec):  # the no-Assistant control arm
            continue
        try:
            load_assistant_class(spec)
        except AssistantLoadError as e:
            raise typer.BadParameter(str(e), param_hint="--assistants") from None
    return ",".join(items)


def _refuse_confusing(cli: dict, env: dict | None = None) -> None:
    """Stop with a clear message when options (or the environment they produce) are confusing."""
    try:  # typer bundles its own click
        from typer._click.exceptions import UsageError
    except ImportError:  # pragma: no cover - older typer uses click itself
        from click.exceptions import UsageError

    from hani2 import conflicts

    problems = conflicts.cli_problems(**cli)
    if env is not None and not problems:
        problems = conflicts.startup_problems(env)
    if problems:
        raise UsageError("\n".join(problems))


def _planned_env(*, experiment: Optional[str] = None, study: Optional[str] = None, opponents: Optional[str] = None,
                 assistants: Optional[str] = None, assistant: Optional[str] = None) -> dict:
    """The environment the server would see with these options (checked before anything is set)."""
    env = dict(os.environ)
    if experiment:
        env["HANI2_EXPERIMENT"] = experiment
    if study:
        env["HANI2_STUDY"] = study
    if opponents:
        env["HANI2_OPPONENTS"] = opponents
    if assistants:
        env["HANI2_ASSISTANTS"] = assistants
    if assistant:
        from hani2.support_agent.settings import parse_assistant_choice

        try:
            mode, klass = parse_assistant_choice(assistant)
        except ValueError:
            return env  # reported by --assistant's own check
        env["HANI2_ASSISTANT"] = env["HANI2_SUPPORT_AGENT"] = mode
        if klass:
            env["HANI2_ASSISTANT_CLASS"] = env["HANI2_SUPPORT_AGENT_CLASS"] = klass
    return env


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    port: Annotated[int, typer.Option("--port", "-p", help="Port to listen on.")] = 5006,
    host: Annotated[str, typer.Option(help="Interface to bind (0.0.0.0 to accept remote connections).")] = "127.0.0.1",
    opponents: Annotated[Optional[str], typer.Option("--opponents", "--opponent", "-o", help="Opponent agent(s) the participants negotiate against: comma-separated negotiators and/or groups (:llm, :template, :notext, :negmas, :classic, :genius, :custom, :pan; with hani2[han]: :han2026-all, :han2026-qualified, :han2026-finalists, :han2026-winners; the year of han.current_year comes from its submissions), e.g. BoulwareTBNegotiator or file:path/to/mine.MyNegotiator.")] = None,
    agents: Annotated[Optional[str], typer.Option("--agents", hidden=True, help="Old name of --opponents.")] = None,
    assistant: Annotated[Optional[str], typer.Option("--assistant", help="Assistant: on (everyone), off (nobody), auto (admins only), or an Assistant class to run for everyone (pkg.module:Class or path/to/file.py:Class).")] = None,
    assistants: Annotated[Optional[str], typer.Option("--assistants", help="Assistant pool: comma-separated Assistant classes and/or Assistant groups (:default, :tutorial, or a group file's key). With more than one, each human keeps one Assistant, balanced across the humans of a study.")] = None,
    no_assistant: Annotated[bool, typer.Option("--no-assistant", help="Run without the Assistant (same as --assistant off).")] = False,
    assistant_type: Annotated[Optional[str], typer.Option("--assistant-type", help="copilot (the full Assistant: it can act and shape the screen) or advisor (an Assistant that only talks, on a fixed screen). Overrides assistant_type of every study; without it, an --assistant class that is an Advisor starts the server in advisor mode.")] = None,
    support_agent: Annotated[Optional[str], typer.Option("--support-agent", hidden=True, help="Old name of --assistant.")] = None,
    no_support_agent: Annotated[bool, typer.Option("--no-support-agent", hidden=True, help="Old name of --no-assistant.")] = False,
    tools: Annotated[Optional[str], typer.Option("--tools", help="Extra tools: comma-separated tool classes (pkg.module:Class or path/to/file.py:Class) and/or tool folders and .py files (every tool in them). Tools with timing 'agent' appear only when the Assistant adds them.")] = None,
    root_path: Annotated[str, typer.Option("--root-path", help="Sub-path the server is mounted under behind a reverse proxy, e.g. /hanplay. Works whether or not the proxy strips the prefix.")] = "",
    study: Annotated[Optional[str], typer.Option("--study", help="Default study for URLs without one, as project/study (see `hani2 study create`). Every study can still be reached at /s/<project>/<study>/.")] = None,
    experiment: Annotated[Optional[str], typer.Option(help="Old name of --study for a study of the default project (an experiment folder).")] = None,
    scenario_set: Annotated[Optional[str], typer.Option("--scenario-set", help="Scenario set to use (see `hani2 sets`), e.g. HAN2026 or ANAC2027. Admins can still change it per session.")] = None,
    set_alias: Annotated[Optional[str], typer.Option("--set", hidden=True, help="Old name of --scenario-set.")] = None,
    scenario_types: Annotated[Optional[str], typer.Option("--scenario-types", help="Extra scenario types: comma-separated Python files or modules that register them (see the Scenarios guide).")] = None,
    scenarios: Annotated[Optional[Path], typer.Option("--scenarios", help="Folder to load saved scenarios from (instead of the settings' scenarios folder).")] = None,
    open_browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open the browser.")] = True,
    page: Annotated[str, typer.Option(help="Page to open: app, play or admin.")] = "app",
    verbose: Annotated[bool, typer.Option(help="Ask negotiators to print what they do.")] = False,
    dev: Annotated[bool, typer.Option(help="Auto-reload the server when Python files change.")] = False,
    models: Annotated[Optional[str], typer.Option("--models", help="Language models to try in order for every session, as provider:model (or connection:model) entries, e.g. anthropic:claude-sonnet-5-5,ollama:qwen3:4b. Replaces the admin's global model chain; a study's or project's own chain still wins (see `hani2 models`).")] = None,
    settings: Annotated[Optional[Path], typer.Option("--settings", help="A YAML file of settings that override the settings folder: top-level env, llm, assistant, autopilot and models keys override that settings file; any other key (negotiation, interface, tools, …) is a key of env.json. Applies to the playground and to sessions outside a project or study; a project's or study's own settings still win.")] = None,
    version: Annotated[bool, typer.Option("--version", help="Show the version and exit.")] = False,
):
    """Start the HANI2 server (app, playground, admin and API on one port)."""
    if version:
        typer.echo(__version__)
        raise typer.Exit()
    _refuse_confusing(
        cli=dict(assistant=assistant, support_agent=support_agent, assistants=assistants, no_assistant=no_assistant,
                 no_support_agent=no_support_agent, study=study, experiment=experiment, opponents=opponents,
                 agents=agents, scenario_set=scenario_set, set_alias=set_alias, models=models),
        # the environment is checked when the server is started (the server checks it again)
        env=None if ctx.invoked_subcommand is not None else _planned_env(
            experiment=experiment, study=study, opponents=opponents or agents, assistants=assistants,
            assistant="off" if (no_assistant or no_support_agent) else (assistant or support_agent)))
    scenario_set = scenario_set or set_alias
    if root_path:
        os.environ["HANI2_ROOT_PATH"] = root_path
    if experiment:
        os.environ["HANI2_EXPERIMENT"] = experiment
    if study:
        from hani2 import projects

        try:
            projects.parse_ref(study)
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="--study") from None
        os.environ["HANI2_STUDY"] = study
    if scenario_types:
        os.environ["HANI2_SCENARIO_TYPES"] = scenario_types
    if scenarios:
        if not scenarios.expanduser().is_dir():
            raise typer.BadParameter(f"{scenarios} is not a folder", param_hint="--scenarios")
        os.environ["HANI2_SCENARIOS_BASE"] = str(scenarios.expanduser().resolve())
    if scenario_set:
        from hani2 import scenario_sets

        found = scenario_sets.resolve(scenario_set)
        if not found:
            raise typer.BadParameter(f"unknown scenario set {scenario_set!r}; available: "
                                     f"{', '.join(scenario_sets.set_names())}", param_hint="--scenario-set")
        os.environ["HANI2_SCENARIO_SET"] = found
    if agents and not opponents:
        typer.echo("note: --agents is now --opponents", err=True)
        opponents = agents
    if opponents:
        _check_opponents(opponents)
        os.environ["HANI2_OPPONENTS"] = opponents
    _apply_assistant_choice("off" if (no_assistant or no_support_agent) else _assistant_option(assistant, support_agent))
    if assistants:
        os.environ["HANI2_ASSISTANTS"] = _check_assistants(assistants)
    _apply_assistant_type(assistant_type, assistant or support_agent)
    if tools:
        os.environ["HANI2_TOOLS"] = _check_tools(tools)
    if models:
        os.environ["HANI2_MODELS"] = models.strip()
    if settings:
        from hani2.config import OVERRIDES_ENV_VAR, read_overrides_file

        path = settings.expanduser().resolve()
        if not path.is_file():
            raise typer.BadParameter(f"{settings} is not a file", param_hint="--settings")
        try:
            read_overrides_file(path)
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="--settings") from None
        os.environ[OVERRIDES_ENV_VAR] = str(path)
    if ctx.invoked_subcommand is not None:
        return
    if verbose:
        os.environ["HANI2_VERBOSE"] = "1"
    _serve(host, port, f"/{page.strip('/')}" if open_browser else None, reload=dev)


@app.command()
def setup(
    force: Annotated[bool, typer.Option("--force", "-f", help="Overwrite existing settings files.")] = False,
    admin_password: Annotated[Optional[str], typer.Option(help="Password for the admin account.")] = None,
):
    """Create the settings folder with defaults, users and sample scenarios."""
    from hani2 import setup as _setup

    _setup.run_setup(force=force, admin_password=admin_password)


@app.command("human-trial")
def human_trial(
    assistant: Annotated[bool, typer.Option("--assistant/--no-assistant", help="Give both participants the Assistant (opponents human+assistant).")] = False,
    port: Annotated[int, typer.Option("--port", "-p", help="Port to listen on (0: any free port).")] = 0,
    home: Annotated[Optional[Path], typer.Option("--home", help="Home folder of the trial server (settings, results). Default: ~/negmas/hani2-trial, never your normal settings folder.")] = None,
    wait: Annotated[float, typer.Option("--wait", help="Seconds to wait for the other participant before an AI opponent takes over (0: wait forever).")] = 0,
    time_limit: Annotated[Optional[int], typer.Option("--time-limit", help="Time limit of each negotiation in seconds (default: the usual one).")] = None,
    open_browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open both participants' pages.")] = True,
):
    """Try a human-against-human negotiation on this machine: a trial server and two linked pages."""
    import socket

    from hani2 import trial

    for var in trial.INHERITED:
        os.environ.pop(var, None)
    t = trial.prepare(home or trial.default_home(), assistant=assistant, wait=wait, time_limit=time_limit)
    os.environ["HANI2_HOME"] = str(t.home)
    if not assistant:
        os.environ.setdefault("HANI2_MODEL_PROBE", "off")  # no language model is needed without the Assistant
    if port == 0:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    base = f"http://localhost:{port}"
    typer.secho("\n  Human against human trial", bold=True)
    typer.echo(f"  Participant A  {base}{t.path(0)}")
    typer.echo(f"  Participant B  {base}{t.path(1)}")
    typer.echo(f"  Results        {t.study_dir / 'results'}")
    typer.echo("  Each link is one participant; two tabs of one browser are enough. Press Start in both.")
    typer.echo("  Stop with Ctrl-C.")
    if open_browser:
        _open_when_ready(base + t.path(0))
        _open_when_ready(base + t.path(1))
    _serve("127.0.0.1", port, None)


@app.command()
def info():
    """Show where HANI2 keeps its files and how it is configured."""
    from hani2.config import experiment_dir, home, results_root, scenarios_dir, settings_dir
    from hani2.server import auth_mode, oauth_providers
    from hani2.support_agent.settings import assistant_mode

    typer.echo(f"version         {__version__}")
    typer.echo(f"home            {home()}")
    typer.echo(f"settings        {settings_dir()}")
    typer.echo(f"scenarios       {scenarios_dir()}")
    typer.echo(f"results         {results_root()}")
    from hani2.projects import default_study

    typer.echo(f"study           {default_study() or '-'}  ({experiment_dir() or 'no study folder'})")
    typer.echo(f"auth mode       {auth_mode()}  (oauth: {', '.join(oauth_providers()) or 'none'})")
    typer.echo(f"assistant       {assistant_mode()}")
    typer.echo(f"assistants      {os.environ.get('HANI2_ASSISTANTS') or 'study / project / assistant_settings.json'}")
    opp = os.environ.get("HANI2_OPPONENTS") or os.environ.get("HANI2_AGENTS")
    from hani2.config import get_env

    opp = opp or ", ".join(get_env("opponents", []) or get_env("agents", []) or []) or "built-in default pool"
    typer.echo(f"opponents       {opp}")


@app.command()
def generate(
    types: Annotated[Optional[list[str]], typer.Option("--type", "-t", help="Scenario type(s). Default: all.")] = None,
    count: Annotated[int, typer.Option("-n", "--count", help="Scenarios per type.")] = 50,
    base: Annotated[Optional[Path], typer.Option(help="Pool directory (default: the scenarios directory).")] = None,
    human_index: Annotated[int, typer.Option(help="The human's negotiator index.")] = 1,
    cache_inverter: Annotated[bool, typer.Option("--cache-inverter/--no-cache-inverter")] = True,
    rebuild_inverses: Annotated[bool, typer.Option("--rebuild-inverses", help="Only rebuild cached inverses.")] = False,
    min_opposition: Annotated[float, typer.Option()] = 0.35,
    max_opposition: Annotated[float, typer.Option()] = 0.90,
    set_reservations: Annotated[bool, typer.Option("--set-reservations/--no-set-reservations")] = True,
    user_reserved_max: Annotated[float, typer.Option()] = 0.10,
    agent_reserved_max: Annotated[float, typer.Option()] = 0.20,
    max_tries: Annotated[int, typer.Option()] = 60,
    seed: Annotated[int, typer.Option(help="The same seed, type and slot always give the same scenario.")] = 0,
    force: Annotated[bool, typer.Option("--force")] = False,
    scenario_set: Annotated[Optional[str], typer.Option("--set", help="Generate the types of this scenario set (default: the active set).")] = None,
    past: Annotated[int, typer.Option("--past", help="Also simulate this many past negotiations per scenario "
                                      "(saved with their conditions in _past_negotiations.yaml); 0: none.")] = 0,
    past_options: Annotated[Optional[str], typer.Option("--past-options", help="The conditions of --past: a JSON/YAML "
                                                        "file or inline JSON, e.g. '{\"opponent_preferences\": \"any\", "
                                                        "\"keep\": \"offers\"}'.")] = None,
):
    """Generate a pool of scenarios (filtered by opposition level), optionally with past negotiations."""
    from hani2.make_scenarios import generate as _gen

    _gen(types=types, count=count, base=base, human_index=human_index, cache_inverter=cache_inverter,
         rebuild_inverses_only=rebuild_inverses, min_opposition=min_opposition, max_opposition=max_opposition,
         set_reservations=set_reservations, user_reserved_max=user_reserved_max,
         agent_reserved_max=agent_reserved_max, max_tries=max_tries, seed=seed, force=force,
         scenario_set=scenario_set, past=past, past_options=past_options)


@app.command()
def sets(
    name: Annotated[Optional[str], typer.Argument(help="Show only this set.")] = None,
):
    """List the scenario sets, their scenario types and which set is active."""
    from hani2 import scenario_sets
    from hani2 import scenario_store as store
    from hani2.scenarios import registry

    registry.load_plugins()
    all_sets, default = scenario_sets.load_sets()
    raw, _ = scenario_sets.raw_sets()
    set_lower = {k.lower() for k in raw}
    active = scenario_sets.active_set()
    strict = store.strict_scenarios()
    if strict:
        typer.echo("Strict scenarios are on: only saved scenarios are served.")
    folders = set(store.available_types())
    for set_name, types in all_sets.items():
        if name and set_name.lower() != name.lower():
            continue
        mark = " (active)" if set_name == active else ""
        mark += " (default)" if set_name == default else ""
        refs = [e for e in raw.get(set_name, []) if e.startswith("@") or e.lower() in set_lower]
        if refs:
            mark += "  = " + " + ".join(raw[set_name])
        typer.echo(f"{set_name}{mark}")
        for t in types:
            st = registry.get(t)
            if st is not None:
                title = st.story.title if st.story else "built-in generator" if st.builtin else "registered generator"
            elif t in folders:
                title = "saved scenarios"
            else:
                title = "MISSING: no generator or folder with this name"
            n_saved = len(store.list_scenarios(t))
            saved = f"{n_saved} saved" if n_saved else "no saved scenarios" + (" (STRICT: cannot serve)" if strict else "")
            typer.echo(f"  {t:16s} {title}  [{saved}]")


@scenario_app.command("new")
def scenario_new(
    type_: Annotated[str, typer.Argument(metavar="TYPE", help="Scenario type to start from (see hani2 sets).")],
    dest: Annotated[Path, typer.Argument(help="Folder to write (for a category: <scenarios>/<Name>/<scenario>).")],
    generate: Annotated[bool, typer.Option("--generate", help="Write a fresh draw of the type's generator "
                                           "instead of its template.")] = False,
    seed: Annotated[int, typer.Option(help="Seed of the draw (with --generate).")] = 0,
    force: Annotated[bool, typer.Option("--force", help="Overwrite DEST.")] = False,
):
    """Write a scenario of TYPE as YAML files to edit by hand."""
    from hani2.config import DEFAULT_SCENARIOS
    from hani2.scenario_store import save_scenario
    from hani2.scenarios import registry

    registry.load_plugins()
    dest = dest.expanduser()
    if dest.exists() and any(dest.iterdir()) and not force:
        typer.echo(f"{dest} exists and is not empty (use --force to overwrite)")
        raise typer.Exit(code=1)
    t = registry.get(type_)
    template = t.story.folder if t and t.story and t.story.folder else DEFAULT_SCENARIOS / type_
    if not generate and template.is_dir():
        shutil.copytree(template, dest, dirs_exist_ok=True)
        typer.echo(f"Copied the {type_} template to {dest}")
    elif t is not None:
        from hani2.make_scenarios import (DEFAULT_MAX_OPPOSITION, DEFAULT_MAX_TRIES, DEFAULT_MIN_OPPOSITION,
                                          make_in_band)

        try:
            s, opp, _ = make_in_band(type_, 0, DEFAULT_MIN_OPPOSITION, DEFAULT_MAX_OPPOSITION, DEFAULT_MAX_TRIES,
                                     seed=seed)
        except RuntimeError:  # no draw in the band: take any
            s, opp, _ = make_in_band(type_, 0, 0.0, 10.0, 1, seed=seed)
        save_scenario(s, dest, info_name="_info.yaml")
        typer.echo(f"Wrote a {type_} scenario (seed {seed}, opposition {opp:.2f}) to {dest}")
    else:
        typer.echo(f"Unknown scenario type {type_!r}. Available: {', '.join(registry.names())}")
        raise typer.Exit(code=2)
    typer.echo("Edit the YAML files, then run: hani2 scenario check " + str(dest))


def _agent_option(mode: str | None, agents: str | None) -> dict | None:
    if mode is None and agents is None:
        return None
    from hani2.past_negotiations import agent_choice

    return agent_choice({**agent_choice(mode or "variable"),
                         **({"agents": [a.strip() for a in agents.split(",") if a.strip()]} if agents else {})})


@scenario_app.command("past")
def scenario_past(
    paths: Annotated[list[Path], typer.Argument(help="Scenario folders, categories or whole scenario directories.")],
    count: Annotated[int, typer.Option(help="How many past negotiations to write per scenario (and role).")] = 10,
    preferences: Annotated[str, typer.Option(help="How the past parties' preferences relate to the scenario's: "
                                             "same, similar or any (different is an old name of any).")] = "similar",
    self_preferences: Annotated[Optional[str], typer.Option(
        help="The same for your side (the participant's role) only (default: as --preferences).")] = None,
    opponent_preferences: Annotated[Optional[str], typer.Option(
        help="The same for the opponent only (default: as --preferences).")] = None,
    self_reserved: Annotated[Optional[str], typer.Option(
        help="Your side's value on disagreement: same, similar or any (default: same with the same preferences, "
             "else similar).")] = None,
    opponent_reserved: Annotated[Optional[str], typer.Option(
        help="The opponent's value on disagreement: same, similar or any.")] = None,
    self_agent: Annotated[Optional[str], typer.Option(
        help="Who negotiated for your side: same, variable, runtime, or a negotiator name (always that one).")] = None,
    self_agents: Annotated[Optional[str], typer.Option(
        help="The negotiators your side's agent is chosen from (comma-separated; default: standard negmas ones).")] = None,
    opponent_agent: Annotated[Optional[str], typer.Option(
        help="Who negotiated for the opponent: same, variable, runtime, or a negotiator name.")] = None,
    opponent_agents: Annotated[Optional[str], typer.Option(
        help="The negotiators the opponent's agent is chosen from (comma-separated).")] = None,
    keep: Annotated[str, typer.Option(help="full (every message with its text) or offers (only the offers).")] = "full",
    human_role: Annotated[Optional[str], typer.Option(
        help="Your side's role (default: the role the participant plays by the default rule).")] = None,
    all_roles: Annotated[bool, typer.Option("--all-roles", help="Write records for every role as your side, "
                                            "so the file serves whichever role the participant gets.")] = False,
    noise: Annotated[float, typer.Option(help="How far similar preferences move (0 to 1).")] = 0.25,
    n_steps: Annotated[int, typer.Option(help="Rounds of each simulated negotiation.")] = 20,
    seed: Annotated[int, typer.Option(help="Extra seed (the scenario's name is always part of it).")] = 0,
    force: Annotated[bool, typer.Option("--force", help="Replace an existing _past_negotiations.yaml.")] = False,
):
    """Simulate past negotiations for scenario folders and save them, with the conditions they were
    generated under, as _past_negotiations.yaml.

    A study that uses past negotiations (the ``information`` setting) uses a folder's file instead
    of simulating its own, so every participant meets the same records. ``runtime`` agents are only
    known in a session: here they vary between the records. Edit the file to add notes or real
    negotiations."""
    from hani2 import information as info
    from hani2 import past_negotiations as pn
    from hani2 import scenario_store as store
    from hani2.scenarios import registry

    for v in (preferences, self_preferences, opponent_preferences, self_reserved, opponent_reserved):
        if v is not None and pn.mode(v, None) is None:
            raise typer.BadParameter(f"{v!r}: use one of {', '.join(pn.CHOICES)}")
    if keep not in pn.KEEP:
        raise typer.BadParameter(f"--keep: use one of {', '.join(pn.KEEP)}")
    registry.load_plugins()
    settings = pn.settings_for(count=count, preferences=preferences, self_preferences=self_preferences,
                               opponent_preferences=opponent_preferences, self_reserved=self_reserved,
                               opponent_reserved=opponent_reserved, self_agent=_agent_option(self_agent, self_agents),
                               opponent_agent=_agent_option(opponent_agent, opponent_agents), keep=keep,
                               noise=noise, n_steps=n_steps, seed=seed)
    if pn.needs_runtime(pn.conditions(settings)):
        typer.echo("note: runtime agents are known only in a session; here they vary between the records")
    n = n_err = 0
    for root in paths:
        for f in store.scenario_folders(root):
            n += 1
            if (f / info.PAST_FILE).exists() and not force:
                typer.echo(f"skip  {f} (has {info.PAST_FILE}; --force replaces it)")
                continue
            s = store._load_dir(f)
            if s is None:
                typer.echo(f"ERROR {f}: does not load")
                n_err += 1
                continue
            roles = [str(u.name) for u in s.ufuns] if all_roles else ([human_role] if human_role else None)
            recs, cond = pn.generate_for(s, settings, roles=roles, seed_text=f"{s.outcome_space.name}|{f.name}")
            info.write_past_file(f, recs, cond)
            agreed = sum(1 for r in recs if r.get("agreement"))
            typer.echo(f"ok    {f}: {len(recs)} past negotiations ({agreed} with an agreement)")
    typer.echo(f"{n} scenario(s), {n_err} with errors")
    if n_err:
        raise typer.Exit(code=1)


@scenario_app.command("check")
def scenario_check(
    paths: Annotated[list[Path], typer.Argument(help="Scenario folders, categories or whole scenario directories.")],
    fill_hints: Annotated[bool, typer.Option("--fill-hints", help="Add the computed hints (most and least "
                                             "important issue, ideal deal) that are missing and save.")] = False,
):
    """Check that scenario folders load, can be shown and save back without loss."""
    from hani2 import scenario_store as store
    from hani2.make_scenarios import scenario_opposition
    from hani2.scenarios import registry
    from hani2.scenarios.story import fill_hints as _fill

    registry.load_plugins()
    n_err = n = 0
    for root in paths:
        folders = store.scenario_folders(root)
        if not folders:
            typer.echo(f"{root}: no scenario folders found")
            n_err += 1
        for f in folders:
            n += 1
            s, errors, warnings = store.check_scenario(f)
            if s is not None and fill_hints and not errors:
                _fill(s)
                info_name = next((x for x in store.INFO_FILES if (f / x).exists()), "_info.yaml")
                store.write_info(s.info, f / info_name)
                s, errors, warnings = store.check_scenario(f)
            extra = ""
            if s is not None and not errors:
                try:
                    extra = f" roles={','.join(store.role_names(s))} outcomes={s.outcome_space.cardinality}" \
                            f" opposition={scenario_opposition(s):.2f}"
                except Exception:  # noqa: BLE001
                    pass
            typer.echo(f"{'ERROR' if errors else 'ok   '} {f}{extra}")
            for e in errors:
                typer.echo(f"    error: {e}")
            for w in warnings:
                typer.echo(f"    warning: {w}")
            n_err += bool(errors)
    typer.echo(f"{n} scenario(s), {n_err} with errors")
    if n_err:
        raise typer.Exit(code=1)


@experiment_app.command("create")
def experiment_create(
    name: str,
    force: Annotated[bool, typer.Option("--force", "-f", help="Overwrite existing files.")] = False,
    assistants: Annotated[Optional[str], typer.Option("--assistants", help="Assistant pool: comma-separated Assistant classes and/or Assistant groups (:default, :tutorial, or a group file's key). With more than one, each human keeps one Assistant, balanced across the humans of a study.")] = None,
    no_assistant: Annotated[bool, typer.Option("--no-assistant", help="Run this experiment without the Assistant (e.g. a competition).")] = False,
    assistant: Annotated[Optional[str], typer.Option("--assistant", help="Assistant for this experiment: on, off, auto, or an Assistant class (pkg.module:Class or path/to/file.py:Class).")] = None,
    no_support_agent: Annotated[bool, typer.Option("--no-support-agent", hidden=True, help="Old name of --no-assistant.")] = False,
    support_agent: Annotated[Optional[str], typer.Option("--support-agent", hidden=True, help="Old name of --assistant.")] = None,
    no_webmcp: Annotated[bool, typer.Option("--no-webmcp", help="Do not expose WebMCP tools to browser agents in this experiment.")] = False,
    opponents: Annotated[Optional[str], typer.Option("--opponents", "--opponent", "-o", help="Opponent agent(s) for this experiment: comma-separated negotiators and/or groups.")] = None,
    tools: Annotated[Optional[str], typer.Option("--tools", help="Extra tools for this experiment: comma-separated tool classes (pkg.module:Class or path/to/file.py:Class) and/or tool folders and .py files.")] = None,
):
    """Scaffold a self-contained experiment folder."""
    from hani2.config import DEFAULT_SCENARIOS, DEFAULT_SETTINGS_DIR, experiments_root, get_settings_file, scenarios_dir

    _refuse_confusing(cli=dict(assistant=assistant, support_agent=support_agent, assistants=assistants,
                               no_assistant=no_assistant, no_support_agent=no_support_agent))
    pool = _check_assistants(assistants) if assistants else None

    exp = experiments_root() / name
    (exp / "results").mkdir(parents=True, exist_ok=True)
    (exp / "questionnaires").mkdir(parents=True, exist_ok=True)
    for fname in ("consent.md", "scenario_order.txt", "announcements.md"):
        dst = exp / fname
        src = get_settings_file(fname)
        if src.exists() and (force or not dst.exists()):
            shutil.copyfile(src, dst)
    q = exp / "questionnaires" / "per_negotiation.yaml"
    if force or not q.exists():
        shutil.copyfile(DEFAULT_SETTINGS_DIR / "questionnaires" / "per_negotiation.yaml", q)
    sdst = exp / "scenarios"
    src_scen = scenarios_dir() if scenarios_dir().is_dir() else DEFAULT_SCENARIOS
    if force or not sdst.exists():
        shutil.copytree(src_scen, sdst, dirs_exist_ok=True)
    import json as _json

    assistant = _assistant_option(assistant, support_agent)
    if no_assistant or no_support_agent:
        assistant = "off"
    if assistant:
        from hani2.support_agent.settings import parse_assistant_choice

        try:
            mode, klass = parse_assistant_choice(assistant)
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="--assistant") from None
        sa = {"mode": mode}
        if klass:
            if ".py:" in klass:
                path, _, attr = klass.rpartition(":")
                klass = f"{Path(path).expanduser().resolve()}:{attr}"
            _check_assistant_class(klass)
            sa["agent_class"] = klass
        (exp / "assistant_settings.json").write_text(_json.dumps(sa, indent=2), encoding="utf-8")
        if mode == "off":
            (exp / "autopilot_settings.json").write_text(_json.dumps({"allowed": False}, indent=2), encoding="utf-8")
            typer.echo("  assistant: off (assistant_settings.json), autopilot: off")
        else:
            typer.echo(f"  assistant: {mode}{' using ' + klass if klass else ''} (assistant_settings.json)")
    if pool:
        from hani2 import projects

        sf = exp / projects.STUDY_FILE
        data = projects.read_yaml(sf)
        data["assistants"] = [x for x in pool.split(",") if x]
        projects.write_yaml(sf, data)
        typer.echo(f"  assistants: {', '.join(data['assistants'])} (study.yaml)")
    if no_webmcp or opponents or tools:
        envf = exp / "env.json"
        env = _json.loads(envf.read_text(encoding="utf-8")) if envf.exists() else {}
        if no_webmcp:
            env["webmcp"] = {"enabled": False}
            typer.echo("  WebMCP: off (env.json)")
        if tools:
            env.setdefault("tools", {})
            extra = list(env["tools"].get("extra") or [])
            extra += [t for t in _check_tools(tools).split(",") if t not in extra]
            env["tools"]["extra"] = extra
            typer.echo(f"  tools: {', '.join(extra)} (env.json)")
        if opponents:
            _check_opponents(opponents)
            env["opponents"] = [o.strip() for o in opponents.split(",") if o.strip()]
            typer.echo(f"  opponents: {', '.join(env['opponents'])} (env.json)")
        envf.write_text(_json.dumps(env, indent=2), encoding="utf-8")
    typer.echo(f"Created experiment at {exp}")
    typer.echo(f"Run it with:  hani2 --experiment {name}   (it is the study default/{name}: /s/default/{name}/play)")


@experiment_app.command("list")
def experiment_list():
    """List experiments."""
    from hani2.config import experiments_root

    root = experiments_root()
    if not root.is_dir():
        typer.echo("No experiments yet.")
        return
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        n = len(list((d / "results").glob("*/results.csv"))) if (d / "results").is_dir() else 0
        typer.echo(f"{d.name:30s} {n} participant(s)")


@users_app.command("list")
def users_list():
    """List user accounts."""
    from hani2 import auth

    for u in sorted(auth.load_users()):
        m = auth.get_meta(u)
        typer.echo(f"{u:24s} {'admin' if auth.is_admin_user(u) else 'user ':5s} {m.get('email', '')}")


@users_app.command("add")
def users_add(
    username: str,
    password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True)],
    admin: Annotated[bool, typer.Option("--admin")] = False,
    email: Annotated[str, typer.Option()] = "",
):
    """Create a user account."""
    from hani2 import auth

    err = auth.validate_new_user(username, password)
    if err:
        typer.secho(err, fg="red")
        raise typer.Exit(1)
    auth.create_user(username, password, consented=True, email=email, **({"role": "admin"} if admin else {}))
    typer.echo(f"Created {username}")


@users_app.command("passwd")
def users_passwd(username: str, password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True)]):
    """Set a user's password."""
    from hani2 import auth

    if not auth.set_password(username, password):
        typer.secho("No such user", fg="red")
        raise typer.Exit(1)
    typer.echo("Password updated")


@users_app.command("remove")
def users_remove(username: str):
    """Delete a user account."""
    from hani2 import auth

    typer.echo("Removed" if auth.delete_user(username) else "No such user")


# --------------------------------------------------------------------------- #
# hani2 replay                                                                 #
# --------------------------------------------------------------------------- #
PathsArg = Annotated[Optional[list[Path]], typer.Argument(help="Recording files or folders (default: every recording in the results folder).")]


def _paths(paths: Optional[list[Path]]) -> list[Path]:
    if paths:
        return [p.expanduser() for p in paths]
    from hani2.config import results_root

    return [results_root()]


def _parse_options(option: Optional[list[str]]) -> dict:
    import json

    out: dict = {}
    for o in option or []:
        k, _, v = o.partition("=")
        try:
            out[k.strip()] = json.loads(v)
        except Exception:
            out[k.strip()] = v
    return out


def _fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def _write_table(rows: list[dict], columns: list[str], out: Optional[Path]) -> None:
    import csv
    import json
    import sys

    if out is None:
        widths = {c: max([len(c)] + [min(40, len(_fmt(r.get(c)))) for r in rows]) for c in columns}
        typer.echo("  ".join(c.ljust(widths.get(c, len(c))) for c in columns))
        for r in rows:
            typer.echo("  ".join(_fmt(r.get(c))[:40].ljust(widths.get(c, 0)) for c in columns))
        return
    if out.suffix == ".json":
        out.write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
    else:
        fh = out.open("w", newline="", encoding="utf-8") if str(out) != "-" else sys.stdout
        try:
            w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        finally:
            if fh is not sys.stdout:  # never close stdout: later output (the pass^k table) still goes there
                fh.close()
    typer.echo(f"wrote {out}", err=True)


@replay_app.command("list")
def replay_list(paths: PathsArg = None,
                all: Annotated[bool, typer.Option("--all", help="Include recordings where no negotiation started.")] = False):
    """List recordings."""
    from hani2.recording import Recording, iter_recordings

    rows = []
    for root in _paths(paths):
        for f in iter_recordings(root):
            try:
                r = Recording.load(f)
            except Exception as e:  # noqa: BLE001
                typer.secho(f"{f}: {e}", fg="red", err=True)
                continue
            if r.start is None and not all:
                continue
            st, sm = r.start or {}, r.summary or {}
            rows.append(dict(id=r.id, user=(r.header.get("session") or {}).get("user"), scenario=(r.scenario or {}).get("name"),
                             opponent=st.get("opponent"), status=sm.get("status") or ("incomplete" if not r.complete else "-"),
                             utility=sm.get("human_utility"), seconds=round(r.duration, 1), events=len(r.events)))
    _write_table(rows, ["id", "user", "scenario", "opponent", "status", "utility", "seconds", "events"], None)
    typer.echo(f"{len(rows)} recording(s)", err=True)


@replay_app.command("show")
def replay_show(path: Path, events: Annotated[bool, typer.Option("--events", help="Print every event.")] = False):
    """Summarise one recording (what was recorded, the result)."""
    import collections
    import json

    from hani2.recording import Recording

    r = Recording.load(path)
    sess = r.header.get("session") or {}
    typer.secho(f"{r.id}", bold=True)
    typer.echo(f"  user {sess.get('user')}  mode {sess.get('mode')}  created {r.header.get('created')}  "
               f"duration {r.duration:.1f}s  complete {r.complete}")
    sc = r.scenario or {}
    typer.echo(f"  scenario {sc.get('name')}  outcomes {sc.get('n_outcomes')}  human seat {sc.get('human_id')}")
    st = r.start or {}
    typer.echo(f"  opponent {st.get('opponent')}  assistant {(st.get('support_agent') or {}).get('name')}")
    typer.echo(f"  result {json.dumps(r.summary, default=str)}")
    c = collections.Counter(e.get("k") for e in r.events)
    typer.echo("  records " + ", ".join(f"{k}={v}" for k, v in c.most_common()))
    tel = collections.Counter(t for _, t, _ in r.telemetry())
    if tel:
        typer.echo("  telemetry " + ", ".join(f"{k}={v}" for k, v in tel.most_common()))
    if events:
        for e in r.events:
            e2 = {k: v for k, v in e.items() if k not in ("full", "delta")}
            typer.echo(f"  {e.get('t', 0):8.3f} {e.get('k'):<10} {json.dumps(e2, default=str)[:200]}")


@replay_app.command("metrics")
def replay_metrics(
    name: Annotated[Optional[str], typer.Argument(help="A metric, column or compare statistic to explain (with --details).")] = None,
    details: Annotated[bool, typer.Option("--details", "-d", help="Explain what each metric measures and how it is calculated (Markdown with LaTeX formulas).")] = False,
):
    """List the evaluation metrics (``--details [NAME]``: the full reference)."""
    from hani2.evaluation import available_metrics

    if details or name:
        from hani2.evaluation.reference import details_markdown

        try:
            typer.echo(details_markdown(name))
        except KeyError:
            typer.secho(f"unknown metric or column {name!r}; see `hani2 replay metrics`", fg="red", err=True)
            raise typer.Exit(1) from None
        return
    for m in available_metrics():
        flag = " (LLM)" if m["needs_llm"] else ""
        dflt = "" if m["default"] else " [not default]"
        typer.secho(f"{m['name']}  — {m['kind']}{flag}{dflt}", bold=True)
        typer.echo(f"    {m['description'].splitlines()[0] if m['description'] else ''}")
        for c in m["columns"]:
            typer.echo(f"      {c['name']:<34} {c['description']}")


MetricsOpt = Annotated[Optional[str], typer.Option("--metrics", "-m", help="Comma-separated metric names (default: every default metric; see `hani2 replay metrics`).")]
LlmOpt = Annotated[bool, typer.Option("--llm", help="Also run the LLM-judged (soft) metrics.")]
OptionOpt = Annotated[Optional[list[str]], typer.Option("--option", help="Metric option key=value (value as JSON), e.g. click_through_seconds=2.")]


@replay_app.command("evaluate")
def replay_evaluate(
    paths: PathsArg = None,
    metrics: MetricsOpt = None,
    llm: LlmOpt = False,
    refresh: Annotated[bool, typer.Option(help="Ask the LLM judge again instead of using cached judgements.")] = False,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Write the table to a .csv or .json file.")] = None,
    columns: Annotated[Optional[str], typer.Option(help="Comma-separated columns to show.")] = None,
    option: OptionOpt = None,
):
    """Compute evaluation metrics for recordings."""
    from hani2.evaluation import evaluate_paths

    res = evaluate_paths(_paths(paths), metrics.split(",") if metrics else None, use_llm=llm, refresh=refresh,
                         options=_parse_options(option))
    for k, errs in res["errors"].items():
        typer.secho(f"{k}: {errs}", fg="yellow", err=True)
    cols = ["id", "user", "scenario", "opponent"] + [c["name"] for c in res["columns"]]
    if columns:
        cols = ["id"] + [c for c in columns.split(",") if c]
    elif out is None:
        cols = cols[:12]
        typer.echo("(showing the first columns; use --out or --columns for more)", err=True)
    _write_table(res["rows"], cols, out)


@replay_app.command("compare")
def replay_compare(
    paths: PathsArg = None,
    by: Annotated[str, typer.Option(help="Group by: opponent, support_agent (the Assistant), user, scenario, experiment, mode, participant_type, persona, …; several fields with commas (opponent,participant_type)")] = "opponent",
    metrics: MetricsOpt = None,
    llm: LlmOpt = False,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Write the group table to a .csv or .json file.")] = None,
    columns: Annotated[Optional[str], typer.Option(help="Comma-separated columns to show.")] = None,
    option: OptionOpt = None,
):
    """Compare groups of recordings (mean per group, scenario-balanced means and pass^k)."""
    from hani2.evaluation import compare_rows, evaluate_paths

    opts = _parse_options(option)
    res = evaluate_paths(_paths(paths), metrics.split(",") if metrics else None, use_llm=llm, options=opts)
    numeric = [c for c in res["columns"] if any(isinstance(r.get(c["name"]), (int, float)) and not isinstance(r.get(c["name"]), bool) for r in res["rows"])]
    cmp = compare_rows(res["rows"], by=by, columns=numeric, success=str(opts.get("success", "agreement")),
                       success_threshold=opts.get("success_threshold"))
    names = [c for c in (columns.split(",") if columns else [c["name"] for c in numeric])]
    rows = [dict(group=g["group"], n=g["n"], **{c: g["mean"].get(c) for c in names}) for g in cmp["groups"]]
    shown = ["group", "n"] + (names if out is not None or columns else names[:10])
    _write_table(rows, shown, out)
    if cmp["reliability"]:
        typer.echo("\npass^k (success = %s):" % cmp["success"])
        _write_table(cmp["reliability"], ["group", "k", "pass_hat_k", "scenarios"], None)


def _board_rows(lb: dict) -> tuple[list[dict], list[str]]:
    """The entries of a leaderboard as flat table rows."""
    ks = sorted({k for e in lb["entries"] for k in e["pass_hat_k"]})
    rows = []
    for e in lb["entries"]:
        r = dict(rank=e["rank"], entrant=e["entrant"], n=e["n"], cells=e["cells"], participants=e["participants"])
        for n in lb["scores"]:
            sc = e["scores"][n]
            r[n] = sc["mean"]
            r[f"{n}_ci"] = (f"[{_fmt(sc['lo'])}, {_fmt(sc['hi'])}]" if sc["lo"] is not None else "-")
            r[f"{n}_coverage"] = sc["coverage"]
        for k in ks:
            r[f"pass^{k}"] = e["pass_hat_k"].get(k)
        r["cost_usd"] = e["cost_usd"]
        r["tied"] = "yes" if e["tied_with_leader"] else ""
        rows.append(r)
    cols = ["rank", "entrant", "n", "cells", "participants"]
    for n in lb["scores"]:
        cols += [n, f"{n}_ci"] + ([f"{n}_coverage"] if n == lb["ranked_by"] else [])
    cols += [f"pass^{k}" for k in ks] + ["cost_usd", "tied"]
    return rows, cols


@replay_app.command("leaderboard")
def replay_leaderboard(
    paths: PathsArg = None,
    track: Annotated[str, typer.Option("--track", "-t", help="han (Human-Agent Negotiation: ranks Opponent agents in sessions without an Assistant) or hi (Hybrid Intelligence: ranks Assistants).")] = "hi",
    board: Annotated[Optional[str], typer.Option("--board", "-b", help="outcome or interaction (default: both).")] = None,
    metrics: MetricsOpt = None,
    llm: LlmOpt = False,
    success: Annotated[Optional[str], typer.Option(help="Success column of pass^k (default: task_success when the scenarios define criteria, else agreement).")] = None,
    success_threshold: Annotated[Optional[float], typer.Option(help="A session succeeds when the success column is at least this (default 1).")] = None,
    relative: Annotated[bool, typer.Option(help="Subtract each cell's mean over all entrants first (removes scenario/opponent difficulty).")] = False,
    min_coverage: Annotated[float, typer.Option(help="Keep a score component only if every entrant has it in at least this share of sessions.")] = 0.5,
    practice: Annotated[bool, typer.Option("--practice", help="Include practice rounds.")] = False,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Write the board(s) to a .json file (everything) or a .csv file (the table; with both boards, one file per board).")] = None,
    reliability: Annotated[Optional[Path], typer.Option(help="A judge reliability report (.json of `judge-reliability -o`): leave out the language-model judged components it did not find ready.")] = None,
    judge: Annotated[Optional[str], typer.Option("--judge", "-j", help="Judge the soft metrics with exactly this model (provider:model), e.g. one the reliability report checked.")] = None,
    official: Annotated[bool, typer.Option("--official", help="An official ranking: without a reliability report (--reliability or env.json evaluation.reliability.report) every language-model judged component is left out.")] = False,
    stratum: Annotated[Optional[str], typer.Option("--stratum", help="hi: combined (default), solo (AI opponents, with Paired fallbacks) or paired (person against person); han: alone (default, the official board), vs_team (HI Solo games against HAN agents) or both (pooled).")] = None,
    ci_unit: Annotated[str, typer.Option("--ci-unit", help="What the bootstrap resamples: participant (default) or match (a sensitivity check for Paired rows).")] = "participant",
    head_to_head: Annotated[bool, typer.Option("--head-to-head", help="hi: also rank the Assistants from their Paired matches (Bradley-Terry on human_advantage).")] = False,
    option: OptionOpt = None,
):
    """Rank the entrants of a competition track on its outcome and interaction boards."""
    import json

    from hani2.evaluation import TRACKS, evaluate_paths, leaderboard

    if track not in TRACKS:
        typer.secho(f"unknown track {track!r}; use han or hi", fg="red", err=True)
        raise typer.Exit(1)
    boards = [board] if board else ["outcome", "interaction"]
    if any(b not in ("outcome", "interaction") for b in boards):
        typer.secho("--board is outcome or interaction", fg="red", err=True)
        raise typer.Exit(1)
    opts = _parse_options(option)
    try:
        res = evaluate_paths(_paths(paths), metrics.split(",") if metrics else None, use_llm=llm or judge is not None,
                             options=opts, judge=judge)
    except ValueError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from None
    for k, errs in res["errors"].items():
        typer.secho(f"{k}: {errs}", fg="yellow", err=True)
    try:
        lbs = {b: leaderboard(res["rows"], track, b, options=opts, success=success, success_threshold=success_threshold,
                              relative=relative, min_coverage=min_coverage, include_practice=practice,
                              reliability=reliability, official=official, stratum=stratum, ci_unit=ci_unit,
                              head_to_head=head_to_head) for b in boards}
    except (ValueError, OSError) as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from None
    if out is not None and out.suffix == ".json":
        out.write_text(json.dumps(lbs if len(lbs) > 1 else lbs[boards[0]], indent=1, default=str), encoding="utf-8")
        typer.echo(f"wrote {out}", err=True)
        return
    for b, lb in lbs.items():
        typer.secho(f"\n{lb['track_title']} — {b} board, {lb['stratum_title']} (ranked by {lb['ranked_by']}"
                    f"{', relative to the cell means' if relative else ''})", bold=True)
        rows, cols = _board_rows(lb)
        if out is not None:
            dest = out if len(lbs) == 1 else out.with_name(f"{out.stem}_{b}{out.suffix}")
            _write_table(rows, cols, dest)
        else:
            _write_table(rows, cols, None)
        comps = "; ".join(f"{n} ({lb['weight_share'][n]:.0%} of its weight): {', '.join(c) or '-'}"
                          for n, c in lb["components"].items())
        typer.echo(f"  components: {comps}")
        left = {n: c for n, c in lb["reliability"]["left_out"].items() if c}
        if left:
            typer.echo("  left out (judge reliability not shown): "
                       + "; ".join(f"{n}: {', '.join(c)}" for n, c in left.items()))
        for w in lb["warnings"]:
            typer.secho(f"  warning: {w}", fg="yellow")
        excl = ", ".join(f"{k} {v}" for k, v in lb["excluded"].items())
        typer.echo(f"  {lb['sessions']} session(s); pass^k success = {lb['success']}" + (f"; excluded: {excl}" if excl else ""))
        typer.echo("  rows per stratum: " + ", ".join(f"{k} {v}" for k, v in lb["strata"].items()))
        for n in lb["notes"]:
            typer.echo(f"  note: {n}")
        h2h = lb.get("head_to_head")
        if h2h is not None and b == boards[0]:
            typer.secho(f"\n  Head-to-head (Bradley-Terry on {h2h['column']}, {h2h['matches']} Paired match(es))", bold=True)
            _write_table(h2h["entries"], ["rank", "entrant", "strength", "matches", "wins", "losses", "ties", "group"], None)
            for n in h2h["notes"]:
                typer.echo(f"  note: {n}")


@replay_app.command("judge-reliability")
def replay_judge_reliability(
    paths: PathsArg = None,
    judge: Annotated[Optional[list[str]], typer.Option("--judge", "-j", help="A judge model (provider:model or connection:model); give two or more.")] = None,
    all_soft: Annotated[bool, typer.Option("--all-soft", help="Also report the soft columns that no combined score uses.")] = False,
    refresh: Annotated[bool, typer.Option(help="Ask the judges again instead of using cached judgements.")] = False,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Write the report to a .md or .json file (the .json is what `leaderboard --reliability` reads).")] = None,
    alpha_min: Annotated[float, typer.Option(help="Minimum Krippendorff's alpha between the judges.")] = 0.667,
    rho_min: Annotated[float, typer.Option(help="Minimum Spearman rho with the matching questionnaire scale.")] = 0.3,
    min_n: Annotated[int, typer.Option(help="Minimum sessions judged by both judges (and questionnaire answers).")] = 10,
    require_validation: Annotated[bool, typer.Option(help="Components without a questionnaire counterpart are never ready.")] = False,
    option: OptionOpt = None,
):
    """Inter-judge agreement (two judge models) and judge–questionnaire correlation per soft
    component of the combined scores, which components may be used in an official ranking, and
    how the scores and leaderboards change with the judge."""
    import json

    from hani2.evaluation.reliability import judge_reliability, reliability_markdown

    try:
        rep = judge_reliability(_paths(paths), judge or [], all_soft=all_soft, refresh=refresh,
                                options=_parse_options(option), alpha_min=alpha_min, rho_min=rho_min,
                                min_n=min_n, require_validation=require_validation)
    except ValueError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from None
    md = reliability_markdown(rep)
    if out is not None:
        out.write_text(json.dumps(rep, indent=1, default=str) if out.suffix == ".json" else md, encoding="utf-8")
        typer.echo(f"wrote {out}", err=True)
    typer.echo(md)


@app.command("simulate")
def simulate_cmd(
    persona: Annotated[list[str], typer.Option("--persona", "-p", help="Persona (repeatable): follower, skeptic, stubborn, click_through or llm; options as name:key=value,… (e.g. stubborn:max_concession=0.1, llm:goal=\"…\")")] = ["follower", "skeptic", "stubborn", "click_through"],  # noqa: B006
    assistant: Annotated[Optional[str], typer.Option("--assistant", "-a", help="The Assistant's class (module:Class or file.py:Class); default: assistant_settings.json")] = None,
    scenario: Annotated[list[str], typer.Option("--scenario", "-s", help="Scenario type (repeatable).")] = ["Trade"],  # noqa: B006
    opponent: Annotated[list[str], typer.Option("--opponent", "-o", help="Opponent (repeatable).")] = ["BoulwareTBNegotiator"],  # noqa: B006
    k: Annotated[int, typer.Option("-k", help="Trials per persona × scenario × opponent.")] = 4,
    n_steps: Annotated[int, typer.Option(help="Rounds per negotiation.")] = 20,
    seed: Annotated[int, typer.Option(help="Seed of the personas (trial i uses seed + i).")] = 0,
    out: Annotated[Optional[Path], typer.Option("--out", help="Write every trial to a .csv or .json file.")] = None,
    temp: Annotated[bool, typer.Option("--temp", help="Write results and recordings to a temporary home instead of HANI2_HOME.")] = False,
):
    """Run simulated participants against an Assistant and report pass^k (a qualifying round).

    Every session is tagged mode: simulated (user sim_<persona>) and is never ranked with human
    participants; its recordings can be evaluated like any other (hani2 replay evaluate, with the
    simulation and error_review metrics)."""
    from hani2 import config
    from hani2.simulator import run_trials

    home = None if temp else str(config.home())

    def progress(tr):
        flag = "" if tr.valid else f"  (invalid: {tr.invalid_reason})"
        u = f"{tr.human_utility:.2f}" if tr.human_utility is not None else "–"
        typer.echo(f"{tr.persona:14} {tr.scenario or '':10} trial {tr.trial}: {tr.status:9} utility {u}  "
                   f"goal {'met' if tr.goal_met else 'missed'}  suggestions taken {tr.suggestions_taken}/{tr.suggestions_seen}{flag}")

    res = run_trials(persona, k=k, scenarios=scenario, opponents=opponent, agent_class=assistant, n_steps=n_steps,
                     seed=seed, progress=progress, home=home)
    if out is not None:
        _write_table(res["trials"], list(res["trials"][0]) if res["trials"] else [], out)
    typer.echo("")
    rows = [dict(group=g["group"], n=g["n"], goal_rate=g["mean"].get("goal_met"),
                 utility=g["mean"].get("human_utility")) for g in res["groups"]]
    _write_table(rows, ["group", "n", "goal_rate", "utility"], None)
    if res["reliability"]:
        typer.echo("\npass^k (success = goal met: a deal worth at least the persona's reservation value):")
        _write_table(res["reliability"], ["group", "k", "pass_hat_k", "scenarios"], None)
    if res["invalid"]:
        typer.secho(f"{res['invalid']} invalid trial(s) left out (time-outs, turn caps, simulator failures).", fg="yellow")


@replay_app.command("export")
def replay_export(path: Path, out: Annotated[Path, typer.Option("--out", "-o", help="JSON file to write.")]):
    """Write a recording as plain JSON (header + events)."""
    import json

    from hani2.recording import Recording

    out.write_text(json.dumps(Recording.load(path).to_json(), default=str), encoding="utf-8")
    typer.echo(f"wrote {out}")


@replay_app.command("open")
def replay_open(
    paths: PathsArg = None,
    port: Annotated[int, typer.Option("--port", "-p")] = 5006,
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    open_browser: Annotated[bool, typer.Option("--browser/--no-browser")] = True,
):
    """Start the server and open the replay tool (also showing recordings in PATHS)."""
    if paths:
        os.environ["HANI2_REPLAY_DIRS"] = os.pathsep.join(str(p.expanduser().resolve()) for p in paths)
    _serve(host, port, "/replay" if open_browser else None)




# --------------------------------------------------------------------------- #
# Tools                                                                        #
# --------------------------------------------------------------------------- #
_TOOL_TEMPLATE = '''"""{title}: {doc}"""

from hani2.tools import Tool, ui


class {cls}(Tool):
    name = "{title}"
    description = "One line saying what {title} does."
    help = """
    **What it shows.** Describe what the participant sees.

    **How to use it.** Describe the controls and how the numbers are worked out.
    """
    icon = "wrench"
    pane = "side"  # upper, lower or side
    timing = "start"  # always, load, start or end

    def view(self):
        offers = len(self.trace())
        return [ui.stat("Offers so far", offers)]
'''

_LLM_TOOL_TEMPLATE = '''"""{title}: {doc}"""

from hani2.tools import LLMTool


class {cls}(LLMTool):
    name = "{title}"
    description = "One line saying what {title} does."
    help = """
    **What it does.** Describe what the participant gets.

    **How it works.** Pressing the button sends the issues and the offers so far to the
    language model with the instructions below; the reply is shown here.
    """
    icon = "sparkles"
    button_label = "Ask"
    prompt = """You help a person who is negotiating. Answer in at most five short bullet points."""
'''


@tools_app.command("list")
def tools_list():
    """List every tool the server would offer, with where it comes from."""
    from hani2.tools.registry import SOURCES, discover_tool_classes, tool_specs

    specs = {s.cls: s for s in tool_specs()}
    for cls in discover_tool_classes():
        spec = specs.get(cls)
        state = "disabled in env.json" if spec is None else (
            f"{spec.pane}/{spec.timing}" + (" admin-only" if spec.admin_only else "") + ("" if spec.enabled else " off"))
        typer.echo(f"{(cls.name or cls.__name__):28} {state:24} {SOURCES.get(cls, '?')}")
        if not (cls.help or "").strip():
            typer.secho(f"{'':28} (no help text: add a `help` attribute)", fg="yellow")


@tools_app.command("path")
def tools_path():
    """Show the folders searched for tool files."""
    from hani2.tools.registry import tool_paths

    for p in tool_paths():
        typer.echo(f"{p}{'' if p.exists() else '  (missing)'}")


@tools_app.command("new")
def tools_new(
    name: Annotated[str, typer.Argument(help="The tool's title, e.g. \"Deal Summary\".")],
    llm: Annotated[bool, typer.Option("--llm", help="Start from LLMTool (a tool that asks the language model).")] = False,
    folder: Annotated[Optional[Path], typer.Option(help="Where to write the file (default: the tools folder).")] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False,
):
    """Create a new tool file, ready to edit, in the tools folder."""
    import re

    from hani2.tools.registry import tools_dir

    words = re.findall(r"[A-Za-z0-9]+", name)
    if not words:
        raise typer.BadParameter("the name needs at least one letter or digit")
    cls = "".join(w[:1].upper() + w[1:] for w in words)
    if cls[0].isdigit():
        cls = "Tool" + cls
    target_dir = (folder or tools_dir()).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / ("_".join(w.lower() for w in words) + ".py")
    if path.exists() and not force:
        typer.secho(f"{path} exists (use --force to overwrite)", fg="red")
        raise typer.Exit(1)
    template = _LLM_TOOL_TEMPLATE if llm else _TOOL_TEMPLATE
    doc = "a tool that asks the language model." if llm else "a HANI2 tool."
    path.write_text(template.format(title=name.strip(), cls=cls, doc=doc), encoding="utf-8")
    typer.echo(f"Created {path}")
    if folder is not None and folder.expanduser().resolve() != tools_dir().resolve():
        typer.echo(f"Start the server with `hani2 --tools {target_dir}` to load it.")
    else:
        typer.echo("New sessions pick it up; edit it and open a new session to see your changes.")


# --------------------------------------------------------------------------- #
# Projects and studies                                                         #
# --------------------------------------------------------------------------- #
def _ref(value: str):
    from hani2 import projects

    try:
        ref = projects.parse_ref(value)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    if ref is None:
        raise typer.BadParameter("give a study as project/study")
    return ref


def _echo_mapping(data: dict, indent: str = "  ") -> None:
    for k, v in data.items():
        if v in (None, "", {}, []):
            continue
        typer.echo(f"{indent}{k:20s} {v}")


@project_app.command("create")
def project_create(
    name: str,
    full_name: Annotated[Optional[str], typer.Option("--full-name", help="Full name shown to participants.")] = None,
    kind: Annotated[Optional[str], typer.Option(help="What is evaluated: opponent, assistant or none (default none).")] = None,
    description: Annotated[Optional[str], typer.Option("--description", help="Short description.")] = None,
    link: Annotated[Optional[str], typer.Option(help="Web page of the project.")] = None,
    year: Annotated[Optional[int], typer.Option(help="Year of the project.")] = None,
    organizer: Annotated[Optional[str], typer.Option(help="Who runs it.")] = None,
    contact: Annotated[Optional[str], typer.Option(help="Contact for participants (e-mail).")] = None,
    opponent_scheduling: Annotated[Optional[str], typer.Option("--opponent-scheduling", help="How opponents are scheduled (see `hani2 scheduling list`), e.g. latin_square, random, cyclic, fixed_order, external.")] = None,
    assistant_scheduling: Annotated[Optional[str], typer.Option("--assistant-scheduling", help="How Assistants are assigned, e.g. balanced, random_fixed, round_robin, random_each, latin_square, cyclic, balanced_subset, random_subset, external.")] = None,
    scenario_scheduling: Annotated[Optional[str], typer.Option("--scenario-scheduling", help="How scenario types are scheduled, e.g. by_participant, set_order, random, latin_square, external.")] = None,
    study_mode: Annotated[Optional[str], typer.Option("--study-mode", help="solo, paired or mixed (unset: derived from the opponents). Checked against the opponents, the Assistant and the project's kind.")] = None,
    opponents: Annotated[Optional[str], typer.Option("--opponents", help="The opponent pool, comma-separated (e.g. human+assistant or :pan,:han2026-finalists).")] = None,
):
    """Create a project (or update its project.yaml)."""
    from hani2 import projects

    sched = _scheduling_options(opponent_scheduling, assistant_scheduling, scenario_scheduling)
    try:
        pr = projects.create_project(name, full_name=full_name, kind=kind, short_description=description, link=link,
                                     year=year, organizer=organizer, contact=contact, scheduling=sched,
                                     study_mode=study_mode, opponents=_csv(opponents))
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    typer.echo(f"Project {pr.name} at {projects.project_dir(pr.name)}")
    typer.echo(f"Add a study with:  hani2 study create {pr.name}/<study> --type prolific|online|lab")


@project_app.command("list")
def project_list():
    """List projects and their studies."""
    from hani2 import projects

    for name in projects.list_projects():
        pr = projects.load_project(name)
        studies = projects.list_studies(name)
        typer.echo(f"{name:24s} {pr.kind:9s} {len(studies)} stud{'y' if len(studies) == 1 else 'ies'}"
                   + (f"  {pr.full_name}" if pr.full_name else ""))


@project_app.command("export")
def project_export(
    name: str,
    out: Annotated[str, typer.Option("--out", help="The folder to write <out>/<project>/ into (for example a website's resources/hani2/projects).")],
    with_settings: Annotated[bool, typer.Option("--with-settings", help="Also copy settings files that may hold keys (env.json, llm_settings.json, models.json).")] = False,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="Replace files that are already there.")] = False,
):
    """Write a project's files (project.yaml, study.yaml of each study, group files, questionnaires, texts)
    to a folder, so they can be committed elsewhere. Results, recordings and caches are never copied."""
    from hani2 import projects

    try:
        res = projects.export_project(name, out, with_settings=with_settings, overwrite=overwrite)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    for f in res["copied"]:
        typer.echo(f"  wrote {f}")
    for f in res["kept"]:
        typer.echo(f"  kept {f} (already there; --overwrite replaces it)")
    for f in res["skipped"]:
        typer.secho(f"  skipped {f} (may hold keys; --with-settings copies it)", fg="yellow")
    typer.echo(f"{len(res['copied'])} file(s) written to {out}/{name}")


@project_app.command("show")
def project_show(name: str):
    """Show a project's settings and studies."""
    from hani2 import projects

    if not projects.project_exists(name):
        raise typer.BadParameter(f"no project {name!r}")
    pr = projects.load_project(name)
    typer.echo(f"{name}  ({pr.path or 'no folder: uses the settings folder'})")
    _echo_mapping({k: v for k, v in pr.to_dict().items() if k != "name"})
    from hani2 import study_modes

    mode = study_modes.resolve_project(name)
    _echo_mode(mode)
    _echo_han_sources(pr.defaults.get("opponents"))
    for e in dict.fromkeys([*pr.errors, *mode.errors]):
        typer.secho(f"  ERROR: {e}", fg="red")
    for st in projects.list_studies(name):
        typer.echo(f"  study {st}")


@study_app.command("create")
def study_create(
    ref: Annotated[str, typer.Argument(help="project/study (a bare name is a study of the default project).")],
    type: Annotated[Optional[str], typer.Option("--type", help="prolific, online or lab (default prolific; kept when updating).")] = None,
    title: Annotated[Optional[str], typer.Option(help="Title shown to participants.")] = None,
    completion_code: Annotated[Optional[str], typer.Option("--completion-code", help="Completion code (Prolific).")] = None,
    completion_url: Annotated[Optional[str], typer.Option("--completion-url", help="Where participants go at the end ({pid} is the participant id).")] = None,
    prolific_study_id: Annotated[Optional[str], typer.Option("--prolific-study-id", help="The Prolific study id.")] = None,
    link: Annotated[Optional[str], typer.Option(help="Web page of the study.")] = None,
    start: Annotated[Optional[str], typer.Option(help="Start date (YYYY-MM-DD).")] = None,
    end: Annotated[Optional[str], typer.Option(help="End date (YYYY-MM-DD).")] = None,
    n_required: Annotated[Optional[int], typer.Option("--n-required", help="Counted negotiations per participant.")] = None,
    end_text: Annotated[Optional[str], typer.Option("--end-text", help="Text of the end page (may use {{variables}}).")] = None,
    base_url: Annotated[Optional[str], typer.Option("--base-url", help="Public address of this server for the printed links (default: HANI2_PUBLIC_URL).")] = None,
    opponent_scheduling: Annotated[Optional[str], typer.Option("--opponent-scheduling", help="How opponents are scheduled (see `hani2 scheduling list`), e.g. latin_square, random, cyclic, fixed_order, external.")] = None,
    assistant_scheduling: Annotated[Optional[str], typer.Option("--assistant-scheduling", help="How Assistants are assigned, e.g. balanced, random_fixed, round_robin, random_each, latin_square, cyclic, balanced_subset, random_subset, external.")] = None,
    scenario_scheduling: Annotated[Optional[str], typer.Option("--scenario-scheduling", help="How scenario types are scheduled, e.g. by_participant, set_order, random, latin_square, external.")] = None,
    study_mode: Annotated[Optional[str], typer.Option("--study-mode", help="solo, paired or mixed (unset: derived from the opponents). Checked against the opponents, the Assistant and the project's kind.")] = None,
    opponents: Annotated[Optional[str], typer.Option("--opponents", help="The opponent pool, comma-separated (e.g. human+assistant or :pan,:han2026-finalists).")] = None,
):
    """Create a study (or update its study.yaml) and print the links to give participants."""
    from hani2 import projects

    r = _ref(ref)
    sched = _scheduling_options(opponent_scheduling, assistant_scheduling, scenario_scheduling)
    try:
        st = projects.create_study(r, type=type, title=title, completion_code=completion_code,
                                   completion_url=completion_url, prolific_study_id=prolific_study_id, link=link,
                                   start=start, end=end, n_required=n_required, end_text=end_text, scheduling=sched,
                                   study_mode=study_mode, opponents=_csv(opponents))
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    typer.echo(f"Study {r} ({st.type}) at {st.path}")
    _print_links(r, base_url)


def _csv(value: Optional[str]) -> Optional[list[str]]:
    return [x.strip() for x in value.split(",") if x.strip()] if value else None


def _echo_mode(info) -> None:
    """The mode block of ``project show`` / ``study show``."""
    from hani2 import study_modes

    if info.declared and not info.mode_error:
        how = "declared"
    elif info.declared:
        how = f"derived from opponents; the declared {info.declared!r} disagrees"
    else:
        how = "derived from opponents"
    typer.echo(f"  study_mode (in use): {info.mode}  ({how})")
    for k, v in info.filled.items():
        typer.echo(f"    filled in: {k}: [{', '.join(v)}]")
    if info.mode in (study_modes.PAIRED, study_modes.MIXED) or info.pairing:
        typer.echo("  pairing (in use):")
        for k, v in info.pairing_effective.items():
            typer.echo(f"    {k}: {v}" + ("" if k in info.pairing else "  (default)"))


def _echo_han_sources(pool) -> None:
    """Where each ``:han<year>-<set>`` entry of a pool comes from."""
    from hani2 import han_submissions, study_modes

    for tok in study_modes.items(pool):
        ht = study_modes.han_token(tok)
        if ht is not None:
            typer.echo(f"  {tok}: {han_submissions.source_text(ht[0])}")


def _scheduling_options(opponents: Optional[str], assistants: Optional[str], scenarios: Optional[str]) -> Optional[dict]:
    """The ``scheduling`` mapping of the --*-scheduling options (``None``: none given); bad names stop here."""
    from hani2 import scheduling

    out = {}
    for dim, value, flag in (("opponents", opponents, "--opponent-scheduling"),
                             ("assistants", assistants, "--assistant-scheduling"),
                             ("scenarios", scenarios, "--scenario-scheduling")):
        if value:
            try:
                out[dim] = scheduling.check_method(dim, value)
            except ValueError as e:
                raise typer.BadParameter(str(e), param_hint=flag) from None
    return out or None


def _print_links(r, base_url: Optional[str]) -> None:
    from hani2 import projects

    links = projects.participant_links(r, (base_url or projects.public_base_url()))
    labels = {"prolific": "Prolific study URL", "participant": "Participant link", "session_code": "Session-code link",
              "play": "Play page", "app": "App (log in)"}
    for k in ("prolific", "participant", "session_code", "play", "app"):
        if k in links:
            typer.echo(f"  {labels[k]:20s} {links[k]}")


@study_app.command("list")
def study_list(project: Annotated[Optional[str], typer.Argument(help="Only this project.")] = None):
    """List studies (project/study, type, participants)."""
    from hani2 import projects

    names = [project] if project else projects.list_projects()
    for p in names:
        for s in projects.list_studies(p):
            r = projects.StudyRef(p, s)
            st = projects.load_study(r)
            res = projects.study_dir(r) / "results"
            n = len(list(res.glob("*/results.csv"))) if res.is_dir() else 0
            typer.echo(f"{str(r):36s} {st.type:9s} {n} participant(s)" + ("  (experiment folder)" if st.legacy else ""))


@study_app.command("show")
def study_show(
    ref: str,
    base_url: Annotated[Optional[str], typer.Option("--base-url", help="Public address of this server.")] = None,
):
    """Show a study's settings and the links to give participants."""
    from hani2 import projects

    r = _ref(ref)
    if not projects.study_exists(r):
        raise typer.BadParameter(f"no study {r}")
    st = projects.load_study(r)
    typer.echo(f"{r}  ({st.path})")
    _echo_mapping({k: v for k, v in st.to_dict().items() if k not in ("name", "project")})
    from hani2 import scheduling

    effective, explicit, errors = scheduling.resolve(r)
    typer.echo("  scheduling (in use):")
    for d in scheduling.DIMENSIONS:
        typer.echo(f"    {d}: {effective[d]}" + ("" if d in explicit else "  (default)"))
    opts = scheduling.options_for(r)
    typer.echo(f"    cross: {opts.get('cross', scheduling.CROSS_DEFAULT)}" + ("" if "cross" in opts else "  (default)"))
    if "assistant_repeats" in opts:
        typer.echo(f"    assistant_repeats: {str(opts['assistant_repeats']).lower()}")
    errors = [*errors, *(f"{w} (a running study: the Assistants wrap around)" for w in scheduling.study_repeat_problems(r))]
    from hani2 import study_modes

    mode = study_modes.resolve(r)
    _echo_mode(mode)
    pools = study_modes.study_pools(r)
    if pools is not None:
        typer.echo("  pools (in use):")
        typer.echo(f"    assistants: {', '.join(pools.assistants) or '-'}  ({pools.assistants_source})")
        typer.echo(f"    opponents: {', '.join(pools.opponents) or '-'}  ({pools.opponents_source})")
        typer.echo(f"    n_required: {pools.n_required}  ({pools.n_required_source})")
    with projects.use_study(r):
        _echo_han_sources(projects.setting("opponents", None, ref=r))
    for e in dict.fromkeys([*st.errors, *errors, *mode.errors]):
        typer.secho(f"  ERROR: {e}", fg="red")
    for w in study_modes.process_warnings(r):
        typer.secho(f"  WARNING: {w}", fg="yellow")
    _print_links(r, base_url)


@study_app.command("balance")
def study_balance(
    ref: str,
    as_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
):
    """How balanced the study's assignment came out: totals, positions, pairs of Assistants used by
    the same person, and the crossing of Assistants with opponents and scenario types."""
    import json as _json

    from hani2 import balance, projects

    r = _ref(ref)
    if not projects.study_exists(r):
        raise typer.BadParameter(f"no study {r}")
    rep = balance.study_balance(r)
    typer.echo(_json.dumps(rep, indent=1) if as_json else balance.render(rep))


@groups_app.command("list")
def groups_list(
    project: Annotated[Optional[str], typer.Option("--project", help="List the groups of this project (its folder, its studies and the settings folder).")] = None,
    study: Annotated[Optional[str], typer.Option("--study", help="List the groups as this study (project/study) resolves them (default: the default study).")] = None,
    kind: Annotated[Optional[str], typer.Option("--kind", help="opponent or assistant (default: both).")] = None,
    builtin: Annotated[bool, typer.Option("--builtin/--no-builtin", help="Include the built-in groups.")] = True,
):
    """List opponent and Assistant groups with their members and where they come from."""
    from hani2 import groups, projects

    try:
        kinds = [groups.check_kind(kind)] if kind else list(groups.KINDS)
        kw: dict = {"project": project} if project else {"ref": projects.parse_ref(study) if study else None}
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    for k in kinds:
        typer.secho(f"{k.capitalize()} groups", bold=True)
        items = groups.list_groups(k, include_builtin=builtin, **kw)
        if not items:
            typer.echo("  (none)")
        for g in items:
            where = g["path"] or "built-in"
            mark = " (shadowed)" if g.get("active") is False else ""
            typer.echo(f"  :{g['key']:<22s} {g['source']:<10s} {where}{mark}")
            if g.get("description"):
                typer.echo(f"      {g['description']}")
            members = g["members"]
            shown = ", ".join(members[:8]) + (f", … (+{len(members) - 8})" if len(members) > 8 else "")
            typer.echo(f"      members: {shown or '-'}")
            if g.get("assistant"):
                typer.echo(f"      assistant: {g['assistant']}")


han_app = typer.Typer(help="HAN agents of the current year, from the submitted zips (han.current_year, han.submissions).")
app.add_typer(han_app, name="han")


def _han_year(year: Optional[int]) -> int:
    from hani2 import han_submissions

    y = year if year is not None else han_submissions.current_year()
    if y is None:
        raise typer.BadParameter("give --year, or set han.current_year in env.json", param_hint="--year")
    return y


@han_app.command("import")
def han_import(
    year: Annotated[Optional[int], typer.Option("--year", help="The year (default: han.current_year).")] = None,
    check: Annotated[bool, typer.Option("--check/--no-check", help="Check, in a separate process, that each class imports.")] = True,
):
    """Unpack each zip of a year's submissions index into its own new folder (nothing in it runs
    while unpacking) and make it the entrant's current version. A new upload gets a new folder."""
    from hani2 import han_submissions

    y = _han_year(year)
    if han_submissions.submissions_dir(y) is None:
        raise typer.BadParameter(f"han.submissions has no folder for {y} in env.json", param_hint="--year")
    results, problems = han_submissions.import_year(y, check=check)
    for p in problems:
        typer.secho(f"ERROR: {p}", fg="red")
    for r in results:
        line = f"{r.entrant:24s} {r.status:10s} {r.sha256[:12]}"
        typer.secho(line + (f"  {r.message}" if r.message else ""), fg="red" if r.status == "error" else None)
    ok = sum(r.status != "error" for r in results)
    typer.echo(f"{ok} of {len(results)} entries ready in {han_submissions.import_root() / str(y)}")
    if problems or ok < len(results):
        raise typer.Exit(1)


@han_app.command("check")
def han_check(
    year: Annotated[Optional[int], typer.Option("--year", help="The year (default: han.current_year).")] = None,
    import_check: Annotated[bool, typer.Option("--import-check/--no-import-check", help="Import each class again (in a separate process).")] = True,
):
    """List a year's entries, their sets, their imported version and whether each class imports;
    report zips the index does not list and module names two entrants share."""
    from hani2 import han_submissions

    y = _han_year(year)
    rep = han_submissions.check_year(y, import_check=import_check)
    typer.echo(f"HAN {y}: {han_submissions.source_text(y)}")
    for p in rep["problems"]:
        typer.secho(f"  ERROR: {p}", fg="red")
    bad = bool(rep["problems"])
    for r in rep["entries"]:
        imp = {True: "imports", False: "DOES NOT IMPORT", None: "-"}[r["imports"]]
        typer.echo(f"  {r['entrant']:24s} {','.join(r['sets']):32s} {r['version'][:12] or '-':12s} {imp:15s} {r['class']}")
        for p in r["problems"]:
            typer.secho(f"      {p}", fg="red")
            bad = True
    for z in rep["unlisted_zips"]:
        typer.secho(f"  zip not in the index: {z}", fg="yellow")
    for mod, who in rep["module_clashes"].items():
        typer.secho(f"  module {mod!r} is used by {', '.join(who)}: only one of them can be loaded per server process",
                    fg="yellow")
    if bad:
        raise typer.Exit(1)


scheduling_app = typer.Typer(help="List the scheduling methods for opponents, Assistants and scenarios.")
app.add_typer(scheduling_app, name="scheduling")


@scheduling_app.command("list")
def scheduling_list(
    details: Annotated[bool, typer.Option("--details", help="Print each method's full description (Markdown).")] = False,
    dimension: Annotated[Optional[str], typer.Option("--dimension", help="Only opponents, assistants or scenarios.")] = None,
):
    """List the scheduling methods a study or project can choose (``scheduling:`` in study.yaml / project.yaml)."""
    from hani2 import scheduling

    try:
        dims = [scheduling.check_dimension(dimension)] if dimension else list(scheduling.DIMENSIONS)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--dimension") from None
    for d in dims:
        typer.secho(f"{d}  (default: {scheduling.DEFAULTS[d]})", bold=True)
        for m in scheduling.methods(d):
            mark = "*" if m.key == scheduling.DEFAULTS[d] else " "
            typer.echo(f" {mark} {m.key:16s} {m.title}: {m.summary}")
            if details:
                typer.echo("")
                for line in m.details.splitlines():
                    typer.echo(f"      {line}".rstrip())
                typer.echo("")
        typer.echo("")


if __name__ == "__main__":  # pragma: no cover
    app()
