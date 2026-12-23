# Changelog

## 0.4.1 (2026-12-23)

**Any agent that runs in a NegMAS tournament runs as an opponent.** Two kinds of agent failed on their
first turn: those that declare `__call__(self, state, **kwargs)` or `__call__(self, state)`, and those
that return their message as a plain string (`SAOResponse(..., data="Hello")`) instead of
`{"text": "Hello"}`. Both now work, in real and practice rounds. The agent's responses and offers do not
change. An agent that returns no response at all now times out the negotiation, as in NegMAS.

**Time limits.**

- A negotiation always ends at its time limit. The limit runs from the participant's countdown. Before,
  a participant who moved first and did nothing was never timed out, and a slow start delayed the limit.
- Admins now play under the same time and round limits as participants by default. They can change both
  in the admin settings.

**Fixes.**

- An action taken just as the previous step was finishing was dropped, and the session then waited
  forever. The action now waits for that step.
- A refused action sends the page the real state.
- An admin playing with `?as_participant=1` is never paired with their own other session, and a new
  click on Play opens a new round for them instead of the old result.
- The test suite also runs on Windows in CI.

## 0.4.0 (2026-12-11)

**Settings for every model entry.** Each entry of a model chain or sequence has a settings panel in
the console instead of a text box. It offers thinking (on/off, or a token budget for Anthropic and
Gemini) and effort (the provider's own levels) where the model supports them, plus temperature,
max output tokens, top p, top k, seed, stop sequences, frequency and presence penalties, the Ollama
context length, and any other parameter. What the model takes is checked with litellm's model list
or the Ollama server's `/api/show`. A model that cannot be checked shows every control, and a
setting the model is known to refuse is left out of calls rather than failing them. Anthropic and
Gemini now both take a thinking budget. New endpoint: `POST /api/admin/models/entry-options`.

**LLM cost in neutral terms.** The `llm_usage` metric now reports tokens the way every provider bills
them: `llm_input_tokens` and `llm_output_tokens`, the cached part of the input
(`llm_cached_input_tokens`) and the reasoning part of the output (`llm_reasoning_tokens`). It also
gives input and output tokens for the Assistant (`support_input_tokens`, `support_output_tokens`)
and the opponent (`opponent_input_tokens`, `opponent_output_tokens`). Recordings now store cached
and reasoning tokens with every call. An Assistant or opponent that uses no language model scores 0
on every column of its role. A session without any call now has a cost of 0 rather than empty;
latency and error rate stay empty. Cached evaluation rows are recomputed once (the judge's values are
kept). The Claude Code harness now counts cache reads and writes as input tokens, and Claude Code and
Codex report the cached part.
Also new: `llm_cache_write_tokens` (input written to the prompt cache, billed differently),
`llm_output_tps` (output tokens per second of call time), and cached, reasoning and cache-write
tokens for each role. A metric that cannot be evaluated for a negotiation never fails the
evaluation: its columns are left empty and the other metrics are computed. Malformed call records
count 0. A finished game whose recording can no longer be evaluated keeps its cached row instead
of leaving the boards.

**Simulated past negotiations** give the Assistant knowledge the human lacks.

- **Six independent conditions:** your side's and the opponent's preferences and values on
  disagreement (`same`, `similar`, `any`), and who negotiated for each side (`same`, `variable`, or
  `runtime`: the opponent being faced, or the human's Assistant on autopilot). Also how many and
  whether to keep every message or only the offers. They are saved with the records and shown to
  the admin, the tool and the Assistant.
- **An on/off switch**, `information.past_negotiations.enabled`, in general, per project or per
  study. Switched on, every record goes to the Assistant unless `human_share` is set. The
  `past_negotiations` keys now merge across the layers, so a study that only flips the switch keeps
  the project's other choices.
- **`hani2 generate --past`** writes past negotiations when making scenarios.
  `hani2 scenario past` takes the new conditions.
- **The scenario explorer** generates them for a scenario and shows a summary table and each
  record as a chat or a 2D plot.
- **The Related Negotiations tool** is for admins by default; `past_negotiations.tool: everyone`
  offers it to participants, without the opponent's side.
- **The Assistant** (Advisor or Copilot) reads them through `get_private_information`,
  `show_past_negotiation` and the new `past_negotiation_preferences`. It never sees the opponent's
  preferences or value on disagreement.

Two types of Assistant, and a lighter prompt for the full one.

- **Advisor and Copilot.** A project or study sets `assistant_type`: `copilot` (the default, the
  full Assistant as before) or `advisor`, an Assistant that only talks with the participant. An
  Advisor answers messages and speaks up on its own with text, pictures, charts, questions with
  answer buttons and notifications; it never changes the screen or acts in the negotiation. Its
  screen is fixed for everyone: the history and the offer area on one side, Preferences, Scenario
  Info and My Results above the chat on the other (three tabs on phones), with no other tool, no
  view switch and no tool moving. A study runs only Assistants of its type; one of the other type
  fails with a clear error, and saving a study whose pool mixes types is refused. Set it in the
  console (**Projects**, *Assistant type*), in study.yaml / project.yaml, with
  `hani2 --assistant-type advisor` (an `--assistant` that is an Advisor sets it by itself) or, for an
  admin, `?assistant_type=` in the URL. See [Assistant types](guide/assistant-types.md).
- **`Advisor`**, a new base class (`from hani2.assistant import Advisor`): override `reply`,
  `on_start`, `on_turn` or `on_end` and return the text; call `say`, `notify`, `ask` and `context`.
  Without overrides it chats through a language model. `advisor_class` and
  `advisor_system_prompt` in assistant_settings.json give an Advisor study its Assistant and the
  built-in Advisor's prompt. The new [Build an Advisor](tutorials/advisor.md) tutorial has five
  short levels (`examples/advisor_tutorial`); the old tutorial is now *Build a Copilot*.
- **Pictures and charts in the chat** (a new ability, `chat_media`, on by default): `post` and `say`
  take `image=` (a picture file, embedded in the message), `chart=` (a Plotly or Matplotlib figure) and display
  `components=`, and the language model has `send_chart`. Copilots have it too.
- **The function index.** A Copilot's language model no longer receives every function's schema
  with every request: it gets the core functions and the Assistant's own in full, a one-line index
  of the rest in its system prompt, and `describe_function` / `call_function` to use them.
  `function_schemas: all` (a setting or a class attribute) brings back the old behaviour. Calls
  through the index are gated and recorded as the function they name.
- **The starting offer** (a new ability, `starting_offer`, off by default; Copilots and Advisors).
  `on_turn` may return a `TurnReply` (`from hani2.assistant import TurnReply`) with any or all of
  `say` (the chat), `offer` and `message`: the offer and message the participant's action panel
  starts with this turn. The turn waits up to `starting_offer_wait` seconds (default 5) for it;
  no answer, a late one or invalid values leave the usual start (the last offer, else the best one).
  See [The participant's turn](guide/assistant.md#the-participants-turn).
- **Lifecycle hooks for every Assistant.** `on_start`, `on_turn` and `on_end` now belong to every
  Assistant, not only the Advisor, and receive the live negotiation (`state`) when they take an
  argument. `set_offer` and `set_message` fill the participant's offer and message from code.
- **The built-in Advisor comments on each offer** the participant receives, in one short line, and
  with `starting_offer` starts their counter-offer (`advisor_turn_notes`, on by default).
- **Move the Advisor's chat.** On the Advisor screen the chat can go full height beside the scenario
  information, pop out into a window, and be pinned back where it was.
- **Advisors fill in offers when asked.** An Advisor may now fill in the participant's offer and
  message (`fill_offer`, `fill_text`, never sending them); the built-in Advisor does it only when
  the participant asks.
- `make_session(assistant_type=...)` runs a headless session of either type; `:tutorial` and
  `:default` follow the study's type; the library shows each Assistant's type.

## 0.3.0 (2026-11-28)

Solo, Paired and Mixed studies with fair assignment of Assistants, user-defined scores over every
criterion, leaderboards for projects and studies with their own pages and an API, self-hosted
Assistants and opponents, named model sequences, a questionnaire library with the questionnaires of
past competitions, a simpler participant interface (the simple view by default, a compact
Preferences tool, the Utility Bar, Send offer in the offer generators), and an Assistant that
answers the interface's AI features. See [Features](features.md) for the full list with links.

**Changes to note when upgrading:** saved scenarios that are not normalized are now played
normalized, so their utilities and scores are not comparable with earlier results (set
`assume_normalized` to keep the old scale). The simple view is the default participant view. The
Assistant no longer chooses its own language models unless an admin turns `model_choice` on.

- **The Assistant answers the interface's AI features.** **Write message**, **Offer from message**, the
  message written for an offer sent without one (`auto_generate`) and the offer read from a sent message
  (`auto_extract`) now go to the participant's Assistant first, as the LLM offer tool already did. The
  default Assistant answers them with the study's own `generation_prompt` and `extraction_prompt` on its
  own model, with its instructions and conversation; the prompts see only what the Assistant may know.
  The interface uses its own model when the Assistant is off, has no chat model, stays busy, returns
  `None`, or is the one sending (its own counter-offers, the autopilot). New capability `llm_features`
  (*Answer the AI features*, on by default; a participant can switch it off) and two methods to
  override, `write_message(offer)` and `offer_from_message(text)`; tutorial level 12 answers them with
  rules. Hosted Assistants get the optional `write_message` / `offer_from_message` events; a Python
  Assistant served with `hani2 host-assistant` always asks for them. A built-in host's `--events` now
  reach HANI2 (they were only listed on `/info`).
- **Everything in the settings files can be set in the admin console.** Every JSON settings page and every
  project and study view has an editor for its whole file (**Edit the file**), so a key without a control
  can still be changed in the console. New controls:
  - **General:** OAuth providers on and off (they were off in the bundled `env.json`, so a client id and
    secret typed on the page were never used), single sign-on (hand-off) providers, admins with a default
    password, the automatic sign-in mode, and the help link.
  - **Negotiation:** recording, the HAN league agents (current year, submissions folders), and the
    `information` defaults for every project.
  - **Participant interface:** text size, the names of the sides, and WebMCP.
  - **Tool settings:** each tool's timing, starting state, guests and first tab, and extra tool folders.
  - **Assistant settings:** the tools the Assistant may add (`toolbox`).
  - **Projects and studies:** *Assistant starts on*, *Questionnaires* (all on or off), every `information`
    key (briefings, issues and actions only the participant decides, the past-negotiation simulation,
    market research details), the reference games of a project's scores, and a study's own self-hosted mode.
    *Custom variables* now refuses the names of settings.
  - **Study forms:** the form named in `env.json` (set or clear it), the switch for all questionnaires, and in
    the item editor every scale label, scoring (scale, reversed, direction, range), when
    an item is asked, and the pre-questionnaire's participant type.
  - **Tests:** a test lists every key of the settings files from the code's own registries and fails when one
    has no control and is not on its short list of file-only keys (generated secrets and power-user evaluation
    settings).
- **A different look in each negotiation.** With `interface.vary_appearance` (`{"assistant": true,
  "opponent": true}`) in the env.json of the settings folder, a project or a study, the Assistant
  and/or the opponent get a colour and an icon of their own in each negotiation of a participant, so
  that each negotiation's Assistant feels like a different one. Each participant walks their own
  sequence of looks: two negotiations in a row never look alike, and a reload continues it. Each
  negotiation's look is in `results.csv` (`assistant_color`, `assistant_icon`, `opponent_color`,
  `opponent_icon`). Off by
  default; the console sets it on the **Participant interface** page. See
  [A different look in each negotiation](guide/interface.md#a-different-look-in-each-negotiation).
- **Questionnaires about the Assistant or the opponent.** Every predefined questionnaire now has `tags` naming the
  party its questions are about: `assistant` (TAM, reliance, intention to use, session feedback), `opponent` (SVI,
  opponent perception, the HAN and ANAC-HAL sets), both (UEQ, UEQ-S, trust in automation), or none (demographics,
  NASA-TLX, SUS, ...). The sets tagged with both say `{{agent}}` for the party and `requires: agent` on their questions.
  Each study fills in the party it evaluates: `opponent` in a HAN project (`kind: opponent`), `assistant` otherwise,
  or the new **Questionnaires ask about** setting (`questionnaire_agent`) of the study or its project. So one form reads
  "I can trust the assistant." in an HI study and "I can trust the opponent." in a HAN study, with the same question
  ids. The Questionnaires page filters by party, the Study forms picker shows each set's party and hides the
  Assistant-only sets in a HAN project, and the preview fills in the layer's party. `hani2 questionnaire list
  --about opponent` lists the sets about one party. See
  [Questionnaires about the Assistant or the opponent](guide/study-forms.md#questionnaires-about-the-assistant-or-the-opponent).
- **The Assistant no longer chooses its language models by default.** The `model_choice` ability
  (the `list_model_sequences` and `use_model_sequence` functions, `use_model_sequence()` and
  `ask_llm(..., sequence=...)`) is now off by default, like `own_models`. An admin turns it on under
  *Abilities granted* on the **Assistant settings** page or with
  `{"capabilities": {"model_choice": true}}` in `assistant_settings.json`. A `model_sequence` set on
  the Assistant's class by its author is used without it. See
  [The Assistant's model sequences](guide/models.md#the-assistants-model-sequences).
- **Questionnaire explorer and form item editor.** The admin console's new **Questionnaires** page lists every
  predefined question set by form, with search: its questions, scales, ✓, source and source link, source warnings (the
  TAM sets'; administrators only), and the path of the file that defines it, with a copy button. Sets without a
  published source can be edited in the app. Saving a bundled set writes an override to
  `settings/questionnaire_library/<id>.yaml` and never touches the package; saving your own set rewrites its file.
  Published instruments (UEQ, UEQ-S, TAM, trust in automation, SVI, NASA-TLX, SUS, or any set whose file has a `url`)
  are read-only, and the API refuses edits to them as well. **Copy as new** turns any set into an editable one with a
  new id (`based_on` and `copied_from` record where it came from), and **New set** starts a blank one. There is no
  delete button: each own set shows its `rm <path>` command. On the **Study forms** page, a form can now be edited
  as **Items**: reorder, remove and edit questions (text, type, labels, options, required), add one from any set or a
  blank one, and edit the title and intro. A notice appears when a scored item of a published instrument changes.
  Raw YAML stays available. `hani2 questionnaire check --set` checks set files with the app's rules. See
  [Your own sets](guide/study-forms.md#your-own-sets) and
  [Editing the items of a form](guide/study-forms.md#editing-the-items-of-a-form).
- **Questionnaires of negotiation competitions.** Eight predefined questionnaires repeat what human-agent
  negotiation competitions asked their participants, as asked: `HAN2026-PreSession`,
  `HAN2026-PostNegotiation` and `HAN2026-PostSession` (the HAN 2026 forms), `HAN2025-PreStudy`,
  `HAN2025-PostSession` and `HAN2025-PostStudy` (the HAN 2025 forms), and `ANAC-HAL2017-PostNegotiation`
  and `ANAC-HAL2018-PostNegotiation` (the likeability questions of the ANAC Human-Agent League). Add them on
  the Study forms page or with `hani2 questionnaire compose`; [Questionnaires](guide/questionnaires.md)
  lists them in their own section.
- **Value on disagreement under *In short*.** The participant's Preferences tool now shows the
  sentence "If you do not reach agreement you get 10% (your best option gives you 100%)." right under
  the *In short* card, where it stays in sight also when the card is folded, instead of below the
  charts, where it was easily missed. A participant who knows only part of their preferences (no
  *In short* card) sees it at the very top of the tool. See [Showing preferences](guide/preferences.md).
- **Participants may switch the weights chart.** With `tools.weights_chart_switch: true` (off by
  default; global, per project or per study; *Participants may switch the weights chart* on the
  console's **Tools** page) the issue weights in the Preferences tools get a small **Bar / Donut**
  toggle. It starts at the configured chart (`tools.weights_chart`, and `tools.weights_chart_window`
  in the tool's window); the human's choice then holds in the pane and the window for the rest of the
  session and is recorded in the session's events. See
  [Showing preferences](guide/preferences.md#weights-as-a-bar-or-a-donut).
- **Preferences: weights as a bar, side by side, normalized or raw.** The issue weights are now
  drawn as one thin coloured bar by default (`tools.weights_chart: bar`; `donut` brings the ring
  back). In a tool pane pinned outside the full view (the simple view) the weights and the value of
  each option sit side by side when the pane allows it. When the tool is enlarged or popped out,
  `tools.weights_chart_window: donut` (or `bar`) draws the weights its own way there, independently
  of the pane (`same`, the default, keeps the pane's chart). `tools.preferences_scale: raw` shows the
  utility function's own numbers instead of normalized percentages (`normalized`, the default;
  preferences that are not normalized are normalized for display with negmas). An issue with more than
  `tools.values_line_above` options (12 by default), or a continuous one, shows its values as a line
  drawn the same way round as the bars. For tool authors: `ui.placed(pane, window)` shows one
  component in a pane and another in the tool's window, and `ui.grid(..., narrow_min=...)` keeps the
  columns side by side in a narrow pinned pane. See [Showing preferences](guide/preferences.md#weights-as-a-bar-or-a-donut).
- **Normalized or raw generated scenarios.** The setting `normalized_scenarios` (global
  `negotiation.normalized_scenarios`, project and study; on by default) keeps every generated
  scenario normalized as negmas normalizes: every deal worth 0 to 1, weights adding up to 1, every
  value function from 0 to 1 (a Trade scenario whose worst deal was above 0 is now stretched to 0).
  Off, generated scenarios are kept as their generators draw them (of the built-in ones only
  Grocery draws preferences that are not normalized, its items' points; simple scenarios, on by
  default, stay normalized). `hani2 generate --no-normalized` does the same for a pool. See
  [Normalized scenarios](guide/scenarios.md#normalized-scenarios).
- **Negotiations run on normalized scenarios.** A scenario that is not normalized is normalized
  (as negmas normalizes) when the negotiation starts, so every number on the negotiation screen is on
  0 to 1; one that is normalized already is used as it is. The Preferences tools in raw numbers show
  the original numbers. `assume_normalized` (project or study) skips the check. **Note:** saved
  scenarios that are not normalized (for example scaled so the best deal is 1 but the worst above 0,
  or compositional scenarios with a constraint) are now played on a different scale, so their
  utilities and scores are not comparable with results recorded before; set `assume_normalized` to
  keep playing them as they are.
- **A wider tools column in the simple view.** On a desktop the simple view's tools column now
  takes 42% of the width by default (as on a tablet), so the Preferences tool shows the weights and
  the option values side by side; it has its own size (`layout.sizes.simple_tools`).
- **Scenario statistics.** Every scenario gets negmas's statistics (opposition, utility ranges,
  rational fraction, the Pareto frontier and the Nash, Kalai, KS and welfare solutions), computed
  in the background when a negotiation starts, in a separate process with a time limit, and cached
  next to the scenario in negmas's `_stats.yaml` (the Pareto frontier only up to
  `scenario_stats.pareto_max_outcomes`, a million by default). Too slow or failing scenarios are
  skipped and say why. They show under **Statistics** on the console's Scenarios page and in the
  new admin-only **Scenario Stats** tool. See [Scenario statistics](guide/scenarios.md#scenario-statistics).

- **Self-hosted Assistants and opponents.** A team runs its Assistant or opponent on its own machine,
  with any language model, by running `hani2 host-assistant my_agent:MyAssistant` or
  `hani2 host-opponent my_neg:MyNegotiator` with its token. HANI2 calls the agent over HTTP (protocol
  `hani2-hosted/1`), and to the rest of HANI2 it looks like a local agent.
    * **How you name one.** Wherever a class is accepted, you can name a hosted agent as
      `remote:<name>`. Organisers register it in **Library → Hosted agents** or with
      `hani2 hosted add|list|check|enable|remove`. A project or study can make a side self-hosted with
      `hosted: {assistants: true}`.
    * **Isolation and safety.** Every negotiation is a separate host session, so concurrent
      negotiations never share state. A hosted Assistant can only do what its capabilities and
      autonomy allow, because everything it asks for runs in HANI2. A slow or unreachable host never
      hangs a negotiation, and its games still count.
    * **What results record.** The registered name, the version and model the host declares, and
      `hosted_failures`.
    * See [Self-hosting an Assistant or opponent](guide/self-hosting.md).
- **Solo, Paired and Mixed studies.** `study_mode` (`solo`, `paired` or `mixed`) declares who
  negotiates with whom, and HANI2 checks it against the pool, the Assistants and the project's `kind`
  when a project or study is saved (a project save re-checks its studies). The `pairing` block (scope,
  how a match is formed, fallbacks) is merged key by key from project to study. Paired studies form
  **matches** from cells. Each person plays each of their Assistants at most once (a hard guarantee),
  totals and cells are balanced as far as arrivals allow, and fallbacks apply when nobody fits. See [Mode](guide/project-management.md#mode-solo-paired-or-mixed) and
  [Paired studies](guide/study-management.md#paired-studies).
- **Fair assignment of Assistants.** New methods `balanced_subset` and `random_subset` give each
  person K of N Assistants. `assistant_repeats` and `cross` (crossing Assistants with opponents) are
  further options, and a re-plan never repeats an Assistant the person already used. `hani2 study
  balance` reports cells, totals, positions and co-occurrence for Solo and Paired studies. See
  [K sessions per person over N Assistants](guide/study-management.md#k-sessions-per-person-over-n-assistants)
  and [Designs, ready to copy](guide/study-management.md#designs-ready-to-copy).
- **User-defined scores over every criterion.** Any number HANI2 measures (metric columns,
  judge ratings, questionnaire scales and items as `q_<id>`) is a *criterion* with a normaliser to
  [0, 1] and a frozen reference. A project or study defines its own scores as weighted means of
  criteria under `scores:`, with `zero_if` and `needs_assistant` rules. The built-in scores use the
  same format. Use `hani2 scores list/show/check/set/remove/enable/duplicate`, the admin endpoints,
  or the score builder in **Projects & Studies**, which previews an unsaved score live (weights in
  effect, dropped parts and a histogram). See [Scores](guide/project-management.md#scores) and the
  [Criteria and scores reference](guide/criteria.md).
- **Leaderboards for projects and studies.** A `leaderboard` block gives a project or a study a
  board. HI boards have the strata `combined`, `solo` and `paired`. HAN boards have `alone`,
  `vs_team` and `both`. A board can take rows from other projects. Intervals are clipped to their
  bounds, and a `visibility` setting controls who can see it. Boards have pages of their own
  (`/s/<project>/leaderboard`, `/s/<project>/<study>/leaderboard`, `/leaderboard`) and an
  **Admin → Leaderboards** page. A website reads them through `GET /api/v1/…/leaderboard` and
  `/api/v1/leaderboards`, with short-lived API tokens (scopes `leaderboard:read` and `leaderboard:admin`).
  `hani2 replay leaderboard` takes `--stratum`, `--ci-unit` and `--head-to-head`. See
  [Leaderboards](guide/project-management.md#leaderboards) and
  [The leaderboard API](guide/project-management.md#the-leaderboard-api).
- **HAN agents of the current year.** `han.current_year` in `env.json` makes `:han<year>-…` groups
  of that year come from the submitted zips. Other years come from `han-agents`, and a year that
  neither covers is refused when saved. Group files can name `entrant`, `own` and `han_year`. See
  [HAN agents by year](guide/project-management.md#han-agents-by-year).
- **A ? for every setting.** Every choice in the project and study editor whose meaning is not
  plain has a **?** that explains it. The texts come from one registry (`GET /api/admin/help`),
  which also generates the new [Settings reference](guide/settings-reference.md).
- **Project management and Study management pages.** Two new guide pages replace *Projects* and
  *Studies*. They cover everything from a project's defaults to results, scores, boards and the
  website API ([Project management](guide/project-management.md),
  [Study management](guide/study-management.md)).
- **Continuous leaderboards.** A board's `update` is one of three rules:
    * `pooled` (as before);
    * `latest` (the newest study replaces the board, for periodic tournaments);
    * `continuous` (every game, recent ones weigh more, with a Kalman filter that flags a probable
      change of agent and ranks by its lower bound).
  
  The rules live in the pure module `hani2.ratings`, which other sites can import or run as
  `python -m hani2.ratings`. See [Leaderboard update modes](guide/project-management.md#leaderboard-update-modes).

- **Named model sequences.** Besides the per-purpose chains, `models.json` can define any number
  of named sequences (`sequences`), and a purpose can name one (`"judge": "judge-strict"`). Built-in
  `tiny`, `offline` (local Ollama only), `small`, `medium` and `large` sequences come with every
  installation. Sequences merge by name across the settings folder, project and study, and any
  layer can override one or disable an inherited one (`{"disabled": true}`). Entries take
  `thinking` (`true`/`false` or a token budget) and `effort` as well as `temperature` and any
  other provider parameter. The Assistant can pick a sequence by name for its replies and for any
  task (`model_choice`, off by default; `use_model_sequence`, `ask_llm(..., sequence=...)`), and
  with `own_models` (off by default) it can define its own sequences signed in with its own keys or
  servers. The **Models** page edits, overrides, disables and tests sequences. `hani2 models list`
  lists them and `hani2 models resolve --sequence` checks one. Results record each sequence used
  (`llm_models`, `purpose@sequence`).
- **A failing tool stays in its own tab.** A tool that raises (when created, in `init`, a hook,
  its view, an input or a button) or takes longer than `tools.render_timeout` seconds to render
  (20 by default) no longer breaks the session or leaves a blank pane: its tab shows that it is not
  working right now, administrators also see the error and the traceback, and the negotiation,
  the other tools and the page carry on. A tool whose constructor raises keeps its tab and shows
  the failure instead of disappearing silently. Tool files that cannot be imported are listed at
  the top of the library's **Tools** page. `tools.isolate_builtin: false` (*Catch built-in tool
  failures*) lets built-in tool errors surface as before, for debugging. See [When a tool
  fails](guide/tools.md#when-a-tool-fails). The same guard covers inputs, buttons, hooks, `init`
  and what the Assistant reads or presses (each gets `tools.render_timeout` seconds; a hung call is
  abandoned and never blocks the page or the Assistant), `sys.exit()` in a tool, and a tool that is
  always too slow (not retried after three timeouts until its tab is opened again); participants
  never see exception text, only administrators do. Tool code from outside is never run with the
session locked, inputs and buttons have the shorter `tools.input_timeout` (8 s), a tool that gave up
rendering has a **Try again** button, and the hooks a hung tool misses are delivered when it returns.
- **Metric catalogue and questionnaires pages.** Every measure is now in a group of similar measures
  (outcome, efficiency and welfare, fairness, task success and rules, process, behaviour, Assistant use,
  activity, questionnaires, language-model judgements, scores, LLM cost, simulation, context). The score
  builder, the board settings and the leaderboard's *Ranked by* show criteria in these groups. A ✓
  marks measures validated against a hand-computed example, and questionnaires validated against their
  source instrument; the Study forms page shows the marks and links the sources. See the [Metric
  catalogue](guide/metric-catalog.md) and [Questionnaires](guide/questionnaires.md).
- **Workload is lower-is-better.** A questionnaire scale whose items all say `direction: lower` (the
  NASA-TLX `workload` scale) is lower-is-better in scores and on boards, instead of higher-is-better.

- **A more compact Preferences tool.** The hints and "What you want on each issue" moved from
  the bottom into the *In short* card on top, which now folds away with a click (and stays folded
  while the tool updates). Every issue sentence ends with an icon as tall as the text: a green arrow
  up (the more, the better), a red arrow down (the less, the better) or two blue arrows meeting
  (best at one value). Administrators can draw the issue weights as one thin horizontal bar instead
  of the donut (`tools.weights_chart: bar`, *Issue weights shown as* on the **Tools** page). For
  tool authors: `ui.kv(..., marks=[...])` puts such an icon after a value, `ui.legend(...)` is a colour key that wraps, and
  `ufun_views.explain_issue` returns an issue's sentence with its direction. See [Weights as a bar
  or a donut](guide/preferences.md#weights-as-a-bar-or-a-donut).
- **Tools on either side in the simple view.** `interface.simple_tools_side` (`right`, the
  default, or `left`) puts the simple view's tools column on either side of the negotiation. The
  console's **Participant interface** page gets a *Layout* group with the starting view, the view
  lock and the tools side. See [Layout views](guide/interface.md#layout-views).
- **Forced value on disagreement.** The project and study setting `force_reserved_value` gives
  the participant the same value on disagreement in every negotiation (for example `0`), whatever
  the scenario says; the opponent keeps the scenario's value. Unset, scenarios keep their own values. In the console: *Forced value on
  disagreement* under *Projects*. See [Forcing the value on
  disagreement](guide/project-management.md#forcing-the-value-on-disagreement).
- **The simple view is the default.** Sessions start in the simple view (the thread, the offer area
  and one tools column) instead of the full view, unless `?view=`, a study or a project
  (`env.json` → `interface.view`) chooses another. Set `interface.view: full` to keep the old start.
  See [Layout views](guide/interface.md#layout-views).
- **Walkthroughs.** Four step-by-step walkthroughs for first-time participants, against an AI and
  with an Assistant, basics and advanced, each with a narrated video. See [Walkthroughs](walkthroughs/index.md).
- **Send offer in the generators' popups.** An offer generator opened in a popup has the same
  buttons and the same disabled reasons as in its pane. When its **Send offer** sends the offer
  (with the typed message), the popup closes, whether the participant or the Assistant pressed it. When the send is refused, the popup stays open and a
  notice gives the reason. The server tells the browser with a `tool_sent` message
  (`OutcomeSelector.offer_sent()`, which also empties the message box). See [Tools in a
  popup](guide/offer-generators.md#tools-in-a-popup).
- **Send offer in the offer generators.** Picking a row in the Utility Bar or the Utility-based
  Selector already puts the deal into the counter-offer, so their **Set Offer** button did nothing
  visible. It is now **Send offer**: it sends the picked deal at once, as the **Send offer** button under the counter-offer
  does (same checks, with the message typed in the message box, which then empties). It is disabled
  while the participant cannot send (the negotiation is not running, not their turn, the autopilot
  is on, text-only mode,
  no deal picked or the counter-offer changed since), and its tooltip says why. Picking a row still
  only fills the counter-offer. An Assistant operating these tools picks a row (action `pick`) to
  fill the offer, and presses `send_offer` only with *Send counter-offers*; the `set_offer` action is
  no longer offered on them (code calling `on_action("set_offer", ...)` still fills the offer).
  **Random** gets **Generate** (fills the counter-offer with a random deal, shown in the tool) and
  **Send offer** (sends it). The **LLM** tool's **Apply to my offer** is now **Set offer** (copies the
  suggestion), next to **Send offer** (sends the suggested offer with its message). With an empty
  instruction its button reads **Recommend an offer** (**Write a message** with *Text only*) and asks
  for that (`ui.button(..., empty_label=, empty_input=)` switches a button's text in the browser
  while an input is empty). When the participant has an Assistant, the LLM tool asks the Assistant
  (`Assistant.suggest_offer`: its own model, instructions and conversation, no functions called)
  instead of the tool's own prompt. This is the new Assistant capability `llm_tool` (*Answer the
  LLM tool*, on by default); the tool's own prompt stays for no Assistant, an Assistant switched off
  or without that capability (or without *Fill the offer* / *Write the message* for the mode), a
  harness model, and Generate pressed by the Assistant itself. Custom
  `OutcomeSelector`s keep **Set Offer**; one opts in with `sends_offer = True` and `pick()`. See [Sending from the
  tool](guide/offer-generators.md#sending-from-the-tool).
- **Admins from a trusted website.** With `"trust_admin_claim": true` in a hand-off provider's settings
  (`auth.sso.<name>`, off by default), a valid, non-guest token with `"admin": true` (the JSON boolean
  only) makes the account an admin of this server. Every hand-off decides again: a token without the
  claim removes that grant. The grant is stored apart from the `role` (as `sso_admin`, per server), so
  admins made on the *Users* page, with `admin.emails` or the built-in `admin` account are never
  demoted. Grants and removals go to the event log (`admin_granted`, `admin_revoked`) and the server
  log. A demoted account (by the claim or on the *Users* page) now loses its admin session at once:
  its next page load gets a new session, and an open page's live connection is closed at its next
  message. Before, the old admin session lasted until the server restarted. See
  [Admins from the website](guide/authentication.md#admins-from-the-website).
- **People-only invitations.** `"ai_fallback": false` in an opponent group file keeps the
  participants arriving with `?group=<key>` to people: no wait-time fallback (they keep waiting), no
  **Play an AI opponent instead** button, no person/AI choice screen, no AI entries in the opponent
  picker (the file's own AI entries are dropped), and the server refuses any request for an AI
  opponent. The default (`true`) changes nothing. While a participant waits with no AI on offer, the
  page now says *Waiting for another participant. The negotiation starts as soon as they are ready.*
  (before, it showed no waiting line under the offer area; this also applies to studies with
  `human_opponent_fallback: false`). See [People-only invitations](guide/human-opponents.md#people-only-invitations).
- **Scenario explorer.** A scenario type's page in the console (Library → Scenarios) shows its
  picture, short and long descriptions, every role's preference summary, its issues, the 2D utility
  plot and the Preferences tool as each role sees it, in sections that fold away. Generators draw
  samples by any generation rule (*Simple* or *Random*, whatever the layer's own setting). See
  [Scenarios](guide/admin.md#scenarios).
- **The Assistant in the tool area.** `presentation.place: tools` (*The open Assistant goes* on the
  Assistant settings page, per layer) opens the Assistant in the tool area, in the open tool's
  place, instead of beside the page; closing it brings the same tool back. A tool open in a popup is
  the tool in front, so the Assistant takes the popup's window; otherwise it fills the tools area of
  the simple view, the tools column of the full view, or the tools column or open tray on tablets.
  With no tool on screen (focus, bare) it opens beside the page as before, and phones keep the
  Assistant tab. The Assistant can change it for its session
  (`set_presentation(place=...)`, the `place` class attribute key, or the model's
  `set_presentation` function). See [The Assistant in the tool area](guide/interface.md#the-assistant-in-the-tool-area).
- **The Utility Bar, a graphical utility inverter.** The new first offer generator: click or drag on
  a 0-100% bar of what deals are worth to you (with how many deals lie at each value and marks at
  your value on disagreement, the opponent's offer and yours) and get one deal from that part, up to
  ten, all of them, or, with an estimate of the opponent (or for admins), the best or the top ten
  for the opponent. A click gives the nearest deals. See [Utility Bar](guide/offer-generators.md#utility-bar).
- **Any tool in a popup.** Every tool pane can open its tool in a floating window that leaves the
  page usable. Outside the full view the offer area gets a button for the first offer generator and
  a **Tools** menu that opens any tool, generators first, in the popup. See
  [Tools in a popup](guide/offer-generators.md#tools-in-a-popup).
- **Scenario Info comes first.** In the tools, the Scenario Info tab now comes before Preferences
  (and is the open tab before the negotiation starts; Preferences come to the front when it starts).
- **The focus view stays the focus view.** When a negotiation starts there, the participant's
  Preferences open in the popup instead of switching the page to the full view.
- **`ui.range_bar`**, a click-or-drag range input for tools, with optional density columns, an
  overlay line and marks.

- **Simple scenarios, on by default.** Generated scenarios use round numbers (option values in steps
  of 5%, weights in steps of 10% that add up to 100%, the value on disagreement in steps of 5%),
  linear "more/less is better" issues and symmetric triangles. A pool serves only its scenarios
  marked `simple: true` while the setting is on (else a simple one is generated). Switch it off
  globally (`negotiation.simple_scenarios`), per project or per study (`simple_scenarios`); see
  [Simple scenarios](guide/scenarios.md#simple-scenarios).
- **A clearer Preferences tool.** An always-visible summary at the top, a caption under *Issue
  weights* and *Value of each option*, the value on disagreement as one sentence under the charts
  ("If you do not reach agreement you get 10% (your best option gives you 100%).") and a *Hints*
  card with the role's hints and what you want on every issue in plain words.
  Option names in the bar charts are no longer cut: the chart makes room for them, and only a very
  long name is shortened in the middle (its start and end stay visible; hover shows it in full).
- **Utility bars by issue.** *Colour the utility bars by issue* (`color_utility_by_issue`, off by
  default) splits every utility bar (the offer on the table, the counter-offer, the confirmation, the
  result and the history) into one coloured segment per issue, the most important first, with a
  legend in the offer area. Linear additive preferences only, and only when the participant knows
  their whole preferences. See [Utility by issue](guide/interface.md#utility-by-issue).
- **`hani2 human-trial`.** One command tries a negotiation between two people on this machine: a
  trial server with its own home folder and two linked pages (two tabs of one browser are enough).
  `--assistant` gives both sides the Assistant. See [`hani2 human-trial`](getting-started/cli.md#hani2-human-trial).
- **Games: people play each other whenever they like.** `human_opponents_first` makes every
  negotiation look for a person first, of any human kind the pool lists, with the AI entries as the
  fallback. `human_opponent_choice` (or `?opponent_choice=1`) lets the participant choose *Play a
  person* (the page shows how many people are waiting) or *Play an AI opponent now*. While waiting,
  *Play an AI opponent instead* is always offered. Pairing is random among those waiting, and
  `human_opponent_codes: false` ignores `?match=` codes. See [A game](guide/human-opponents.md#a-game).
- **Invitations play with the inviter's Assistant or agent.** A group file in the page's URL that
  names one Assistant (or `none`) always gives exactly that Assistant, over the study's pool, its
  scheduling, the participant's choice and the on/off setting. A group file whose `agents` lists one
  agent makes it the only opponent. See [Play against an invited agent](guide/human-opponents.md#play-against-an-invited-agent).
- **Guests from the sign-in hand-off.** A token with `guest: true` (plus `invited_by`, `name`) signs in
  someone without an account on the website, bound to one study the provider lists in
  `guest_studies`, with one session per browser. Results record `invited_by`. A new hand-off after a
  finished negotiation starts a new one. See [Guests](guide/authentication.md#guests).
- **`questionnaires: false`** in a study switches every questionnaire off, whatever the environment
  variables name.
- **A bare view with no tools, and studies that fix the view.** The fourth view, `bare`, shows the
  history, the offer area and the Assistant, and no tools on any device. `env.json` →
  `interface.view` sets the starting view and `interface.view_locked` keeps participants and the
  Assistant in it. See [Layout views](guide/interface.md#layout-views).
- **The Assistant shapes the interface.** `set_layout` switches between all four views; the new
  `set_offer_display` (capability `offer_display`) rewrites how offers read over the scenario's
  defaults, and `set_interface` (capability `interface`) changes the participant's display settings
  and adds a checked style sheet. A new tutorial, [Shape the interface](tutorials/interface.md), and
  level 11 of the [Assistant tutorial](tutorials/assistant.md#level-11-the-interface-they-ask-for) show how.
- **Human opponents.** A project or study can have its participants negotiate with each other: the
  opponent entries `human` (another participant without an Assistant) and `human+assistant` (with one)
  pair participants as their scenario loads, within a project or by `?match=<code>`. This covers team
  against team, human against human, and a team against a human alone (two studies). Each side keeps
  its own page, tools and Assistant. If nobody joins, an AI opponent takes over after
  `human_opponent_wait` seconds. A participant who leaves ends the negotiation. Results record
  `opponent_kind`, `match_id`, `opponent_user` and `abandoned`. See [Human opponents](guide/human-opponents.md).
- **Participants can choose the scenario, the opponent and the Assistant** when the admin allows it.
  Each negotiation starts with HANI2's usual pick; participants may then choose another from the
  allowed set (any of the pool, or a list). The playground's setting (`playground.choices`) never
  reaches a project or study; projects and studies allow it in their own `env.json` (`choices`),
  and Prolific studies never do. The admin console edits it on **Negotiation → What participants
  may choose**, and the results record a participant's pick as `user`. See
  [What participants may choose](guide/configuration.md#what-participants-may-choose).
- **The character steps aside while its conversation is open.** Clicking the Assistant's character
  opens the conversation (next to it, or in the dock) and hides the character with its speech
  bubbles; closing the conversation brings it back, unless the participant has hidden it.
- **Documentation.** Every tool has its own section with a screenshot, the admin-only ones and the
  example tools included ([Tools](guide/tools.md#the-tools-one-by-one)). A new
  [Offer generators](guide/offer-generators.md) page covers the Utility-based Selector, the LLM tool
  and Random, and how to write your own. [Language models](guide/llms.md) explains installing,
  choosing and testing local Ollama models. Every level of the [Assistant tutorial](tutorials/assistant.md)
  has a screenshot, and an [Assistant template](downloads/hani2-assistant-template.zip) can be
  downloaded. The screenshots come from `scripts/screenshots/make_screenshots.py`.
- **An estimate of the opponent's preferences.** The Assistant (new `opponent_model` capability,
  `set_opponent_estimate`), Python code (`session.set_opponent_estimate`) or anything that sets the
  human negotiator's negmas `opponent_ufun` can provide one. While it is set, participants get the
  Negotiation Plot drawn with the estimate, and the Utility-based Selector can show the opponent's
  estimated utility and choose deals by it. Both say clearly that it is an estimate; admins switch
  the plot between the estimate and the real preferences, and a banner says which one it shows.
  See [An estimate of the opponent's preferences](guide/tools.md#an-estimate-of-the-opponents-preferences).
- **The participant can hide the Assistant's character.** An eye button on the character (or
  **Show the character** in My settings) hides it, and the header's **Assistant** button then
  appears, even when the Assistant is shown only as a character. The button in the Assistant panel
  brings the character back. With the new `presentation` capability an Assistant chooses how it
  appears (panel, character or both), from the start with the `presentation` class attribute or
  later with `set_presentation`, and can stop the participant from hiding the character
  (`may_hide=False`) or from bringing it back (`may_show=False`). See
  [How the Assistant appears](guide/assistant.md#how-the-assistant-appears).
- **The Assistant answers even when it runs out of tool calls.** A model that kept calling functions
  until `max_tool_iterations` showed "(Stopped after too many tool calls without finishing.)"; it is now
  asked once more, with functions switched off, to answer from what it found, and the human sees that
  answer (or a short apology).
- **Study forms per project and study.** Consent, a pre-questionnaire, a questionnaire after each
  negotiation and a new post-session questionnaire (after the last counted negotiation, before the
  completion link) can each be set up per project and overridden or switched off (`enabled: false`)
  per study. Prolific and online participants can be asked for consent in the session
  (`auth.participant_consent`). The admin console's new **Study forms** page edits, checks and
  previews them. See [Study forms](guide/study-forms.md).
- **Predefined questionnaires.** Complete question sets for UEQ, UEQ-S, TAM, trust in automation, the
  Subjective Value Inventory, NASA-TLX, SUS, demographics and more can be added to any form, in the
  admin console or with `hani2 questionnaire compose`. See
  [Study forms](guide/study-forms.md#predefined-questionnaires).
- **Counterbalanced Assistants.** The `latin_square` and `cyclic` Assistant scheduling methods have
  every participant work with every Assistant once, one per counted negotiation, in a balanced order.
  See [Scheduling methods](guide/scheduling.md#assistants).
- **The pre-questionnaire reaches Prolific and online participants.** It was skipped for them before.
- **A study can start the Assistant switched on** for Prolific and online participants
  (`assistant_starts_on: true` in study.yaml or project.yaml, or `PROLIFIC_ASSISTANT_ON=1`).

- **Ollama cloud models through a local server are accepted.** Model names ending in `-cloud`
  (for example `gpt-oss:120b-cloud`) now work through a local Ollama server (`ollama`), also with the
  pi harness. They use the server's `ollama signin` account; check that the account's plan covers
  your use. See [Models](guide/models.md).
- **Files are read and written as UTF-8 on every system.** Settings, texts, scenarios, results CSV
  files and the metric reference no longer use the Windows code page, which failed on non-ASCII
  text (for example, the metric reference page in the admin console).
- **Decision times are right on coarse clocks.** Recordings time their events with a high-resolution
  clock, and the `timing` metric pairs each action with the turn event written before it. On Windows
  with Python 3.11 and 3.12, an opponent that answered within one 15 ms clock tick made the next turn
  look as if it started at the action, giving a decision time of 0 and a false `click_through` flag.

## 0.2.0 (2026-11-20)

Projects and studies on one server, a shared library of scenarios, opponents, Assistants and tools,
a new admin console, recording, replay and evaluation with HAN / HI leaderboards, simulated
participants, scenario sets and new scenario types, model chains, sign-in from a trusted website,
and many fixes. See [Features](features.md) for the full list with links.

- **Serve under a sub-path.** `hani2 --root-path /hanplay` (or `HANI2_ROOT_PATH`) mounts the whole
  server under a path behind a reverse proxy, whether the proxy strips the prefix or forwards it
  unchanged. See [Installation](getting-started/installation.md).
- **HAN opponent groups.** The optional `han` extra (`pip install "hani2[han]"`, from the
  `han-agents` package) adds `:han<year>-all`, `-qualified`, `-finalists` and `-winners` opponent
  groups, such as `:han2026-finalists`. See [Opponents](guide/opponents.md).
- **Utility-based Selector covers the whole range by default.** The width slider starts at 100 %, so
  the range runs from the minimum up to your best outcome; the range is measured from your worst to
  your best outcome, so un-normalized utility functions work too.
- **Admin pages report failed requests.** When loading a list (projects, studies, users, results,
  events, texts) or a user / connection action fails, the admin pages now show the error instead of
  failing silently.
- **Dead connections are noticed.** When the server stops answering the page's ping (a connection that
  hangs without closing), the page now shows "Reconnecting…" and reconnects instead of looking
  connected while nothing works.
- **No doubled chat messages.** A chat message the page already shows (for example, one that is in the
  snapshot sent when the connection is re-established) is no longer added a second time.
- **Starting is never silently lost.** If the page cannot open its session, the error screen now has a
  *Try again* button; pressing *Start negotiation* while the connection is down shows a "Not connected"
  notice instead of doing nothing.
- **One `page_view` per page view.** The negotiation page no longer records another `page_view` event
  each time its connection to the server is re-established.
- **Number fields keep offers in range.** The number field of a continuous or wide-range issue (and
  `number` controls) no longer sends empty, partial or out-of-range values: out-of-range text is outlined
  and any such text reverts to the last valid value when you leave the field. The server also refuses an infinite value
  for a whole-number issue instead of failing.
- **Persona options may contain commas.** In `name:key=value,…` persona specs (`hani2 simulate -p`),
  a value such as `llm:goal="Keep it under 300, please",reservation=0.5` is no longer split at its comma;
  options are separated only by commas that start a new `key=`.
- **`kalai_distance` handles degenerate scenarios.** When one side's best utility equals its reservation
  value, or utilities are infinite, computing the Kalai–Smorodinsky point no longer fails (which left the
  whole `optimality` group empty) or picks an outcome below a reservation value. Pareto outcomes with
  non-finite utilities are skipped, and the metric is empty if no remaining one is acceptable to both sides.
- **Model fallback is triggered by real model failures only.** A failed model call now moves to the next
  entry of the chain based on the error's type and HTTP status, and on messages saying the *model* is not found;
  errors that merely contain "not found" (a missing tool, quoted text) no longer switch the session's model.
- **Replacing a Library upload keeps the index in step.** When a replaced `.py`/`.zip` upload no longer
  defines a class it had before, that class's entry is now dropped instead of staying in the Library as a
  dangling item.
- **Practice rounds no longer count in results.** The score, negotiation and agreement counts of
  *My Results* and *All Results* and the leaderboards leave out practice rounds; the results table
  still lists them.
- **Closed sessions stay closed.** Closing a session (or the server dropping it) now cancels its
  timers: a pending auto-start or auto-load of the next negotiation, its warning toast and the time-limit
  check no longer fire later on the closed session.
- **`ui.html()` is sanitised with an allowlist.** The HTML is now cleaned with DOMPurify, which keeps only
  plain HTML tags and attributes, instead of a blocklist that let through `javascript:` links hidden by
  entities or whitespace, SVG links, `data:` links and form actions. SVG, MathML and forms are no longer
  rendered in this component.
- **Language-model errors no longer leak secrets to the browser.** When a model call fails, participants
  see a generic message with a one-line summary of the error, secrets masked and URLs removed (in
  the Assistant chat, offer extraction, the instruction tool and LLM tools), and admins see the error with API keys, Bearer tokens and stored secrets masked. The full error is
  written only to the server log.
- **Default passwords are no longer left open.** Every server start warns about a default account
  (`admin`, `user`) that still has its well-known password, and a server listening on a non-loopback
  interface refuses the admin login with `adminpass` until it is changed with `hani2 users passwd admin`.
  The new `auth.default_password_login` setting (`auto`, `refuse`, `allow`) applies the rule behind a
  reverse proxy or switches it off.
- **Every fallback model is tried.** When calls running at the same time failed on the same model,
  one of them moved past the next model of the chain without trying it (and could give up early);
  each call now tries every later model in order, and the session's model only moves forward.
- **The interface no longer freezes while the Assistant sends with `auto_extract` / `auto_generate`.**
  The language model used to run while the session was locked, so every click, edit and update
  waited for it. It now runs unlocked, and the send is refused if the offer, the message or the
  turn changed meanwhile. See [Language models](guide/llms.md).
- **One session per browser, even on a double load.** Two tabs, a double page load or a retry that
  open the same session at the same moment now share one session instead of each making one (which
  split the history, duplicated result rows and left a tab attached to a discarded session).
- **Participants arriving together get distinct rotation offsets.** The shared
  `_prolific_fallback_counter.txt` (the opponent rotation outside a study) is now updated under a
  thread and file lock and written atomically, so two participants can no longer get the same offset.
- **`?admin=1` and `?opponents=` are for admins.** For other users both are ignored, so a shared
  link no longer shows the opponent picker or the opponent's type, and cannot choose arbitrary
  opponent classes. `?group=` still works for everyone. See
  [The `?admin=1` switch](guide/authentication.md#the-admin1-switch).
- **The playground uses your account when you are logged in.** `/play` in a logged-in browser records
  the rounds under that account and shows them in **My Results**; without a login it is the guest
  playground as before. See [The playground and guests](guide/authentication.md#the-playground-and-guests).
- **Sign-in from a trusted website.** A website with its own accounts, such as the ANAC competition
  site, can sign its users straight into HANI2 with a short-lived signed token: the account
  (`anac_<id>`) is made on the first visit, and the login page shows *Continue with your ANAC
  account*. "Test my agent" links can open a participant's own opponent (HAN) or Assistant (HI) as
  that signed-in user. See [Sign-in from a trusted website](guide/authentication.md#sign-in-from-a-trusted-website).

- **Security fixes.** An email typed at self-registration no longer makes an account an admin through
  `admin.emails` (only OAuth and admin-made accounts count). Non-admin pages can no longer load a
  `file:` opponent from the URL (`?opponents=file:…`) or the opponent picker; group files still can.
  Usernames may not start with `.` or `_`, and `gh_` / `g_` are kept for GitHub and Google sign-in.
- **Fixes.** Refused *End* / *Send* / *Accept* clicks (not your turn, double clicks) no longer mark,
  clear or log anything; the Assistant's offer, accept and end functions report what actually
  happened; LLM offer extraction reads the nested reply; text-only studies never send a hidden
  pre-filled offer; questionnaire answers count only while a questionnaire is open; the
  Utility-based Selector renders the next scenario before it starts; the phone layout no longer
  scrolls sideways; a tool or the Assistant filling the offer no longer wipes the typed message;
  actions taken while reconnecting are kept, with a notice, instead of lost; pass^k is computed per
  scenario and opponent; the assertions judge re-judges when `evaluation.assertions` changes.
- **More fixes.** A malformed layout or WebSocket frame can no longer stop a session from starting
  or end its connection; the Assistant's below-reservation warning and `Tool.transcript()` no longer
  show the participant values they are not meant to know; decision times of sessions without a
  browser are measured from the start of the turn, so the `click_through` flag no longer fires on
  every one of them; a blank key in `study.yaml` takes the project's default, and a study's `env.json`
  wins over its project's `project.yaml` for the scenario set, roles, time limit and number of
  steps; `-o -` no longer closes standard output; WebMCP read-only mode no longer switches tools on or
  chats with the Assistant; in the web app, clicking a divider without dragging keeps its size, a
  tool's options menu closes on an outside click, a stale connection's late events no longer replace
  the live one, and the consent page returns to the page that needed it (keeping `?group=`).
- **End-to-end tests.** `tests/e2e` drives a real server in Chromium with Playwright (the new `e2e`
  extra; skipped without it).

- **Scenario picture styles.** The *Scenario Info* tool now shows the picture small, beside the
  story, by default. A menu next to the *Picture* switch picks *Small*, *Large* (full width above
  the story, as before) or *Watermark* (faintly behind the story); it is a participant setting
  too (`scenario_picture_style`, defaulted and locked like the others), and scenarios set their
  own default with `picture_style` in `_info.yaml`. Tools lay pictures out with content with the new `ui.figure`
  component. See [Scenario pictures](guide/scenarios.md#scenario-pictures).
- **Scenario picture and full description are participant settings.** *Show the scenario's
  picture* (`show_scenario_picture`, on) and *Open the full scenario description*
  (`open_scenario_description`, off) are in **My settings**; their defaults and whether
  participants may change them are set for all projects, one project or one study on the
  **Participant interface** page (`env.json → interface.prefs` and
  `interface.participant_settings`). The *Picture* switch of the *Scenario Info* tool changes
  the same setting and is hidden when participants may not change it. See
  [`interface`](guide/configuration.md#interface).
- **Judge reliability for the combined scores.** `hani2 replay judge-reliability --judge A --judge B`
  (or `judge_reliability()`) has two judge models score the same recordings. For every
  language-model judged component of `han_interaction`, `hi_assistant` and `hi_team`, it reports
  how far the judges agree (Krippendorff's α, Spearman's ρ, the mean difference, and exact and
  within-one agreement) and how well the judges correlate with the matching questionnaire scale. It
  says which components are ready for an official ranking, and shows how the scores and the
  interaction leaderboards change with the judge. `hani2 replay leaderboard --reliability
  report.json` leaves out the components that are not ready, and `--official` leaves out every
  judged component unless there is a report. `evaluate_paths(..., judge="provider:model")` judges
  with exactly one model. See [Judge reliability](guide/evaluation.md#judge-reliability).
- **Leaderboards for the Human-Agent Negotiation and Hybrid Intelligence tracks.** Each track has
  an **outcome** board and an **interaction** board. HAN ranks opponent agents by what they
  obtained (`han_outcome`) and by how well they behaved as opponents (`han_interaction`). HI ranks
  Assistants by what the team obtained (`hi_outcome`) and by how well they worked as Assistants and
  as a team (`hi_interaction` = `hi_assistant` + `hi_team`). Scores are cell-balanced means with
  95 % confidence intervals that resample participants, with pass^k reliability and cost. Every
  entrant is scored on the same components. Use `hani2 replay leaderboard`, **Leaderboard** in the
  replay tool or `POST /api/replay/leaderboard`. See
  [Tracks and leaderboards](guide/evaluation.md#tracks-and-leaderboards).
- **Combined scores.** A new metric, `scores`, combines outcome, rule checks, judge, questionnaire
  and log columns into six numbers in [0, 1] per session, each with its coverage. Weights can be
  changed in `env.json → evaluation.scores`.
- **Evaluation criteria per scenario.** An `evaluation` block in `_info.yaml` (targets on outcome
  columns, rule checks, facts the Assistant must convey and assertions) makes every session
  pass/fail (`task_success`, the default success criterion of the HI leaderboard's pass^k). The
  block is hidden from the participant, the Assistant and the opponent, and stored in the
  recording. See [Evaluation criteria](guide/scenarios.md#evaluation-criteria).
- **Rule checks.** A new metric, `rule_checks`, flags mistakes that the utility table proves:
  accepting a deal worth less than no deal, suggesting one, the opponent doing so, and sessions
  that failed because of the opponent or the system. A new judged metric, `task_judge`, checks the
  scenario's facts and assertions.

- **Simulated participants.** `hani2 simulate` (and `hani2.simulator`) lets a persona play the
  human seat of headless sessions, for cheap, repeatable trials and pass^k before the human study,
  as a qualifying round for Assistant entrants. Scripted personas: `follower` and `click_through`
  (easy), `skeptic` and `stubborn` (hard). A language-model persona has a goal, a private
  reservation value, a temperament and an instruction to disclose information gradually, and ends
  with `###STOP###`. Sessions are tagged `mode: simulated` (users `sim_<persona>`), get no
  questionnaires, never count as study participants and are never ranked with humans: the admin
  console shows them in a separate **Qualifying round** table, and `replay compare` keeps them in
  their own groups. Success is `goal_met`, a deal worth at least the persona's reservation value.
  The new `simulation` metric reports it, along with validity, suggestion uptake and
  scripted-persona conformance. `error_review` gains a **simulator** source
  (`simulator_errors`, `simulator_critical_errors`) for auditing the simulator. See
  [Simulated participants](guide/simulation.md).
- **Pre-questionnaire and participant types; stratified leaderboards.** An opt-in questionnaire
  (`"pre_questionnaire": "expertise"` in `env.json`, or `questionnaires/pre_questionnaire.yaml`)
  is shown once before a participant's first negotiation. Its `participant_type` answer (e.g.
  novice / experienced / expert) is stored in the new `participant_type` results column, and the
  leaderboard is also shown per participant type. Results also gain `mode`, `persona` and
  `goal_met` columns. See
  [Pre-questionnaire and participant types](guide/study-management.md#pre-questionnaire-and-participant-types).
- **Scenario pictures.** The *Scenario Info* tool shows a picture of the scenario under its
  title, with a *Picture* switch to hide it. Put `picture.svg` (or `.png`, `.jpg`, ...) in a
  scenario or category folder, optionally with `picture_dark.svg` for the dark theme, or name
  them in `_info.yaml` (`picture: {light: ..., dark: ...}`). Every bundled scenario has a light
  and a dark vector picture. Tools can show pictures with the new `ui.image` component. See
  [Scenario pictures](guide/scenarios.md#scenario-pictures).
- **Who knows what: the participant and the Assistant can know different things.** The new
  `information` setting (per project, study or server) splits information so
  that the two must work together. *Past negotiations*: records of earlier negotiations in the
  same scenario between parties with similar (or the same, or different) preferences, shared
  out between the participant (a new **Past Negotiations** tool) and the Assistant. A scenario
  folder can ship its own in `_past_negotiations.yaml` (`hani2 scenario past` writes it).
  *Preferences*: the participant may know only the issue weights and the Assistant only the
  option values (or any other mix), with deal values hidden from a side that knows only part.
  *Market research*: statistics on how preferences in the scenario are usually distributed,
  for the Assistant, the participant (a **Market Research** tool) or both. A new Assistant
  ability, `private_info` (`get_private_information`, `show_past_negotiation`), gives the
  Assistant its share; it cannot read the participant's private tools. Results rows and
  recordings say who held what. See [Who knows what](guide/information.md).
  *Dual control*: private briefings (in `_info.yaml` per role, or in the setting) give one side a
  limit that is not in the preferences; the human sees theirs in a **Briefing** tool and the
  Assistant must ask about it. Their constraints are checked against the agreement
  (`constraints_met`). `control.human_only_issues` and `control.human_only_actions` keep
  decisions for the human: the Assistant can only suggest them.
- **Compositional scenarios: find where Assistants fail.** `hani2 compose` builds scenarios from
  difficulty factors (number of issues, opposition, ZOPA size, a hidden constraint, a deceptive
  opponent, time pressure). Every scenario is verified automatically (each factor in its band, a
  non-empty ZOPA, a reachable target deal, a constraint that bites), and the sampler picks a balanced
  set. `hani2 compose run` plays the set with an Assistant or a baseline through the autopilot, and
  `hani2 compose report` shows the target attainment, agreement rate and constraint violations per
  factor level, with the factors ranked by how much they hurt. The new `factors` metric adds the
  factor levels and target attainment to any evaluation. Two new deterministic opponents:
  `helpers.HonestTBNegotiator` and `helpers.DeceptiveTBNegotiator`, which bluffs. See
  [Compositional scenarios](guide/compositional.md).

- **Ablations as diagnostics.** Three new conditions and a report that compares them cell by cell
  (scenario × opponent × the human's side), never as pooled means:
  - **No-Human**: the Assistant alone on autopilot, its negotiation ceiling. `hani2 ablation run`
    plays it headlessly.
  - **Oracle**: a new admin-only Assistant ability, `opponent_utility` (off by default; the
    `get_opponent_utility` function and the `opponent_view()` helper), gives the Assistant the
    opponent's utility function. This is the information ceiling.
  - **A no-Assistant control group**: the Assistant pool member `none`, as in
    `assistants: [TeamX, none]`.

  `hani2 ablation report` gives the **added-value score** (team − human alone) and the other gaps:
  autopilot − team, autopilot − human alone, and the oracle gains. `--by assistant` gives one
  added-value score per Assistant. Recordings now store each negotiation's condition, and the
  autopilot driver every time autopilot is switched on or off. The new `condition` metric and the
  `results.csv` columns `assistant_condition`, `oracle`, `opponent_info_tools` and
  `autopilot_driver` expose it. Evaluation rows also carry `assistant` (as assigned) and
  `human_index`. See [Ablations](guide/ablations.md).
- **Admins can negotiate as a participant.** **Negotiate as a participant** in the account menu
  (or `?as_participant=1`) opens a separate session with exactly the participants' interface: no
  opponent type, no scenario or opponent pickers, no admin controls. It is not counted as a study
  participant. See [Negotiate as a participant](guide/admin.md#negotiate-as-a-participant).
- **Settings are per project and study; the settings drawer holds only what the user may change.**
  The negotiation page's settings drawer (**My settings**) now shows only what the current user may
  adjust. The session settings administrators used to change there (timing, rules, scenarios and
  opponents, tools) are on the admin console's **Negotiation** page, which now covers every key of
  `env.json → negotiation`, per layer. A new **Participant interface** page (`env.json → interface`)
  decides, for all projects, one project or one study, which settings participants may change
  (`participant_settings`: the display settings, layout, theme, and the Assistant's switch,
  autonomy, abilities and delivery), their defaults (`prefs`), whether participants may move tools
  between panes (`negotiation.allow_moving_tools`) and how notifications behave. Hidden controls are
  refused by the server as well. See [`interface`](guide/configuration.md#interface).
- **Start-time settings file: `hani2 --settings overrides.yaml`.** Its keys override the settings
  folder's `env.json`, `llm_settings.json`, `assistant_settings.json`, `autopilot_settings.json`
  and `models.json`; projects and studies still win over it, so it shapes the playground and
  sessions outside a study. See
  [Start-time settings file](guide/configuration.md#start-time-settings-file).
- **Pinned messages.** A new Assistant ability, `pin` (`pin_message`, `unpin_message`, and the
  `pin_message()` / `unpin_message()` helpers), pins markdown at the top or bottom of the screen;
  the panes shrink to make room. See [Pinned messages](guide/assistant.md#pinned-messages).
- **Notification list.** Every notification is kept in the session; a bell in the header shows the
  unread count and lists them all. Notifications stay `interface.notifications.toast_seconds`
  (default six seconds).
- **The Assistant as a character.** `assistant_settings.json → presentation.style`: `panel` (as
  before), `persona` (a movable character in the corner; its notifications come out of it as
  speech bubbles and clicking it opens the conversation), `both`, or `choice` (the participant
  picks). See [The Assistant as a character](guide/interface.md#the-assistant-as-a-character).

- **Harness connections: Claude Code, Codex and pi.** A connection can run an installed agent
  harness instead of calling the API (`--provider claude-code|codex|pi`; `pip install
  'hani2[harness]'` for the Claude Agent SDK). Harness entries sit in model chains like any other,
  with a check and the same fallback. Plain completion works for every purpose that a harness may
  serve, including LLM opponents (through a litellm custom provider); the Assistant's functions run
  through Claude Code (in-process MCP) and pi (an RPC bridge), and every call goes through the
  Assistant's dispatcher, so capabilities and recordings apply. Usage rules are enforced in code:
  API keys only, an isolated config folder and `HOME` per connection, an allowlisted environment,
  no built-in tools, no user settings, memory files, hooks, plugins or MCP servers, an empty working
  folder, and caps on time and turns. Following Anthropic's and OpenAI's terms, Claude Code and
  Codex serve only the judge and the console's Test (never participants), and Codex runs without
  any tools. The Connections page gains a **Harnesses** group (installed?, version, sign-in,
  purposes). See [Harnesses](guide/models.md#harnesses).
- **Subscription sign-ins are not offered.** The ChatGPT-plan and GitHub Copilot device sign-ins
  are removed (from the presets, the console, `hani2 connections login` and the API): their
  providers' terms do not clearly allow a third-party application to use them to serve others.
  Stored connections of that kind load disabled and say why; `chatgpt:` and `copilot:` entries are
  skipped. See
  [Subscription sign-ins](guide/models.md#subscription-sign-ins-are-not-offered).
- **Model chains and connections.** Language models are now chosen from an ordered list of
  entries (`{connection, model, params, label}`) tried until one is available, so a session falls
  back to the next model when a provider is down, a key is missing or a model is not offered. One
  model may appear several times with different parameters. Chains are kept per purpose
  (`default`, `assistant`, `opponent`, `tools`, `text`, `judge`) in a layer's `models.json`.
  Precedence: the study's > the project's > the start-time list (`hani2 --models
  "anthropic:claude-sonnet-5-5,ollama:qwen3:4b"` / `HANI2_MODELS`) > the settings folder's > the
  old `provider`/`model` settings, which keep working as a one-entry chain. **Connections** sign in
  to providers with an API key (stored 0600 in the settings folder, always masked), a key in an
  environment variable or nothing (a local Ollama server). There
  are presets for Anthropic (API keys only: Anthropic does not permit Claude plan sign-in in
  third-party apps), OpenAI, Ollama Cloud, local Ollama, Gemini, OpenRouter, Groq,
  Mistral, DeepSeek, Azure, Bedrock and OpenAI-compatible servers, and any other litellm provider
  can be used too. Every model call (the Assistant, LLM opponents, tools, offer extraction and
  message writing, the evaluation judge) uses the session's resolved entry. It is checked once with
  a short time-out and a cache, kept for the session, and moved to the next entry after a hard
  failure (`model_fallback` event). When nothing is available the session shows a banner and logs
  `model_unavailable`. The old local-Ollama fallback is now an entry of the chain. Results rows gain
  `assistant_llm`, `assistant_llm_entry`, `opponent_llm`, `opponent_llm_entry` and `llm_models`;
  recordings gain `models`. New admin pages **Connections** and **Models**, new commands
  `hani2 connections …` and `hani2 models list|resolve`, and new endpoints
  `/api/admin/connections`, `/api/admin/providers` and `/api/admin/models`. See
  [Models and connections](guide/models.md).
- **Scenario details from a set, with a plot of the outcome space.** In the console, the entries
  of a scenario set (and of any opponent, Assistant or tool group) open forward: an item shows its
  full details page, a nested group its members, and going back keeps the group's unsaved edits.
  A scenario's details add **Outcome space**, negmas's 2D utility plot (all outcomes, the Pareto
  frontier, the Nash, Kalai, Kalai–Smorodinsky and maximum-welfare points, the no-deal regions),
  the participant's role against each other role; large or continuous outcome spaces are sampled.
  The plot loads after the details (`plot_token` in `GET /api/admin/scenarios/{name}`, then
  `GET /api/admin/scenarios/plot/{token}`), so it never delays the page.
- **Scheduling methods.** A study (`study.yaml`) or a project (`project.yaml`, for all its
  studies) chooses how HANI2 schedules each dimension, merged per dimension:
  `scheduling: {opponents: ..., assistants: ..., scenarios: ...}`. Opponents: `latin_square`
  (default, balanced Williams design), `random`, `cyclic`, `fixed_order`, `external`. Assistants:
  `balanced` (default, fixed per human, fewest first), `random_fixed`, `random_each`,
  `round_robin`, `external`. Scenarios: `by_participant` (default), `set_order`, `random`,
  `latin_square`, `external`. A `schedule.json` still wins; `external` uses only it (a missing
  opponent or scenario is filled in and flagged `external:missing` with a `scheduling_missing`
  error event; a missing Assistant fails loudly). Results rows gain `opponent_scheduling`,
  `assistant_scheduling` and `scenario_scheduling`. New `hani2 scheduling list [--details]`,
  `--opponent-scheduling`, `--assistant-scheduling` and `--scenario-scheduling` on `hani2 study
  create` / `hani2 project create`, `GET /api/admin/scheduling-methods`, and `scheduling`,
  `scheduling_effective` and `errors` in the admin study endpoints (unknown names are refused).
  The docs render maths (KaTeX). See [Scheduling methods](guide/scheduling.md).
- **The configured Assistant fails loudly too.** An `agent_class` in `assistant_settings.json`
  (also written by `hani2 experiment create --assistant <class>`) that cannot be loaded or
  created no longer falls back to the built-in Assistant: the session runs without one and shows
  the error (banner, toast, `assistant_failed` event, `assistant_error` column), as for assigned
  Assistants.
- **Confusing combinations are refused.** `--assistant <class>` with `--assistants`,
  `--assistant off` / `--no-assistant` with `--assistants`, a new option with its
  old name (`--support-agent`, `--experiment`, `--agents`, `--set`), the matching environment variables
  (`HANI2_ASSISTANT_CLASS` + `HANI2_ASSISTANTS`, `HANI2_STUDY` + `HANI2_EXPERIMENT`, old and new
  names with different values), `opponents` + `agents` in `env.json`, a setting given twice in
  `study.yaml` / `project.yaml`, and group files whose `assistant` and `support_agent` disagree
  are refused with a message saying which to use. Old names alone keep working.
  `hani2 experiment create --assistants` now writes the pool to the experiment's `study.yaml`
  (it was ignored). See [Confusing combinations](guide/configuration.md#confusing-combinations).
- **Metric reference.** Every evaluation metric and column now says what it measures and exactly how
  it is calculated: a formula, how to read it, its range and direction, a worked example and the
  caveats, with figures of the outcome space (Pareto frontier, Nash and Kalai–Smorodinsky points,
  distances) and of the move types. The texts live in the metric definitions (`Column` / `metric`
  take `formula`, `details` and `range`; dynamic columns such as `q_<id>` have patterns) and are shown
  by `hani2 replay metrics --details [NAME]`, by `GET /api/replay/metric-reference`, by the ⓘ buttons
  and the searchable **Metric reference** panel of the replay tool, and by the new
  [Metric reference](guide/metrics.md) page (generated by `scripts/make_metric_reference.py`). The docs
  and the web app render math with KaTeX; the app's `Markdown` component takes `math` to render
  `$...$` and `$$...$$` (a `$` followed by a space or a closing `$` before a digit stays text, `\$`
  is a literal dollar).
- **Library and groups.** Scenarios, opponents, Assistants and tools now share one model: list
  them with their source (built-in, registered, uploaded, linked) and groups, add your own by
  uploading a `.zip` or `.py` or by linking a path or class spec, remove what you added, and
  manage groups, per layer (settings, project or study). New `hani2 library` commands and admin
  API under `/api/admin/library` ([Library API](reference/library-api.md)). Uploaded code is
  checked by loading it the way HANI2 will, archives are unpacked safely, and scenario names that
  equal or start like a registered type are refused. Scenario links live in
  `scenario_links.yaml`; uploaded and linked code in `library.yaml`; and a category is now found
  in the study's, the project's or the settings' scenarios folder, so a project with its own
  `scenarios/` folder still serves the settings' categories. See
  [Library and groups](guide/library.md).
- **Groups of groups everywhere.** Opponent, Assistant and tool groups may list other groups
  (`@key`, or `:key` as before), like scenario sets: expanded in place, duplicates dropped,
  case-insensitive, cycles reported and broken (an opponent group that listed itself used to
  recurse forever). One implementation serves every kind.
- **Tool groups and placement per view.** Tools have `groups` (built-in: `information`,
  `visualization`, `recommendation`, plus `admin`, `assistant` and `all` from their metadata) and
  `tools.yaml` defines more groups and the tools a study `offer`s (default: every tool). Tools
  also have a `placement` per view (full, simple, focus: pane, order, shown or hidden), set on the
  class, in `env.json` → `tools.overrides` or per layer in `tools.yaml`; sessions move the tools
  when the view changes and remember the participant's arrangement per view. Nothing moves
  unless a placement is configured.
- New dependency: `python-multipart` (uploads).
- **A new admin console, laid out like system settings.** A sidebar with a search field and the
  pages in groups (Activity, Studies, Library, Server, Accounts); each page is a list of rounded
  groups of rows with switches, pop-up menus, steppers and text fields, and rows that open
  sub-pages with a back button. Search finds any setting by its label, hint or key across all
  pages and jumps to it. Light and dark themes, phone layout (the sidebar becomes a list page),
  keyboard navigation. Every earlier section is kept; old URL fragments still work.
- **Layer-explicit saving.** Settings pages, texts, scenario sets and pools say where they save:
  the settings folder (all projects), a project or a study, picked at the top of the page. Values
  are shown as in effect at that layer, and saving writes only the changed values to that layer's
  own file (a "set here" mark with a reset button shows overrides). A console opened under
  `/s/<project>/<study>/admin` starts on that study's layer, and the API refuses a settings write
  from inside a study that names no layer (409), so the shared settings are never written by
  accident. New: `GET /api/admin/layers`, `?layer=` on the settings endpoints, `PATCH` and
  `DELETE` (with `key`) of settings files.
- **Projects & Studies page**: edit `project.yaml` and `study.yaml` with form fields (defaults,
  overrides, scheduling, custom variables kept on save), the participant links with copy buttons,
  results counts and the Assistant balance (`GET .../studies/{study}/balance`).
- **Texts page**: welcome text, consent, scenario sets and custom order per layer, with the
  layer each text comes from, a live preview with the text variables filled in, the unknown
  variables, and the list of variables.
- **Scenarios, Opponents, Assistants and Tools explorers** (one shared explorer on the
  [library API](reference/library-api.md)): the groups (scenario sets; opponent, Assistant and
  tool groups) with where each is defined, its raw entries and its members after composition
  (`@name`), editing per layer with warnings for unknown entries, classes that do not load and
  cycles; uploading (`.zip`, `.py`) and linking items with their notice and warnings; the items
  with their source and groups, removing what was added at a layer; the default scenario set, the
  opponent and Assistant pools (`GET`/`PUT /api/admin/pools/{kind}`) and the Assistant balance.
  The **Tools** page also chooses the tools sessions are offered and has a **placement editor**:
  per tool and view (full, simple, focus) shown or hidden, pane and order, written to the
  layer's `tools.yaml`. A scenario type's page shows its roles, issues, sample utilities and a
  generated example (`GET /api/admin/scenarios/{name}`). The Server page *Tools* is now *Tool
  settings*.
- **Library additions.** Removed and replaced uploads are moved to the layer's `.trash` folder
  instead of being deleted; a broken `library.yaml`, `scenario_links.yaml` or
  `scenario_sets.yaml` is refused (409) instead of being overwritten; archive bytes are also counted
  while unpacking; saving a group returns `warnings`; an empty `offer` (`[]`) is kept and offers no tool (it used to
  be dropped, so the layer inherited); new `GET`/`PUT /api/admin/library/scenarios/default` and
  `POST /api/admin/library/{kind}/describe`.
- **Scheduling in the console.** The Scheduling groups of a project and a study use
  `GET /api/admin/scheduling-methods`, show the method in effect, and **About these methods**
  renders the formulas. A `PUT` of a study or project with `scheduling: {}` inherits every
  dimension again.

- **Scenarios shape how offers are shown.** A scenario's display (`hani2.display.OfferDisplay`, in
  its `display.py` or passed to `register`) can now define four views: the one-line `text`, the
  offer in the `history`, the offer `on_table` and the counter-offer `controls`. Views are lists
  of `ui` components; `None` keeps the default. Custom controls edit the normal draft: inputs
  named after an issue set it, other inputs and buttons call `on_input` / `on_action`, which return
  the issue values to set, and the new `ui.issue(name)` places the default field of one issue in a
  custom layout. New `_info.yaml` keys need no code: `offer_template`, `value_labels` and
  `issue_widget` (`buttons`, `select`, `slider` — new in the default editor — or `number`), and
  `issue_format` now applies to every scenario and to the editor's buttons. Split scenarios
  (Estate, Resources) show what each side gets in the history and on the table, and their editor
  asks how many items *you* get, with a *Split evenly* button (also right when the participant
  plays the other role). A failing display falls back to the defaults; `hani2 scenario check`
  exercises every view. Old `DefaultOutcomeDisplay.str(...)` displays still work. See
  [Showing offers](guide/scenarios.md#showing-offers).
- **Groups and assignment.** Opponent groups (`groups/<key>.json`) and the new Assistant groups
  (`assistant_groups/<key>.json`, members under `assistants`) can live in a project, shared by its
  studies; a token `:key` or `?group=key` is looked up in the study's results folder, the study
  folder, the project folder, the settings folder and then the built-in groups (new built-in
  Assistant groups `:default` and `:tutorial`). Relative `syspath` folders are relative to the file.
  A group file's `assistant` key (old name `support_agent`) names the Assistant for participants
  arriving with that group, switched on from the start, so a team can try its own Assistant from a
  link. A study's Assistant pool comes from the URL (admins), the group file, `schedule.json`
  (per slot or top level, new `assistant` field), `hani2 --assistants` / `HANI2_ASSISTANTS`
  (new), `assistants` in study.yaml / project.yaml, or `agent_class`; with more than one Assistant,
  each human keeps one for the whole study, balanced across the study's humans (fewest first,
  ties in pool order; admins and playground guests not counted; drop-outs counted), stored in the
  study's `assignments.json`. In a study, opponents follow a balanced Latin square over the pool
  and scenario types are spread by participant index (a `schedule.json` still wins). An assigned
  Assistant that cannot be loaded now fails loudly (an error notice, an `assistant_failed` event,
  no silent fallback). Results rows gain `assistant`, `assistant_group`, `assistant_class`,
  `assistant_error` and `opponent_group`; events, recordings and the admin sessions list carry
  them too. New `hani2 groups list` and admin endpoints to list groups and to read, write and
  delete a project's group files and to read a study's assignments. See
  [Assistant pools and assignment](guide/assistant.md#assistant-pools-and-assignment) and
  [Latin squares](guide/opponents.md#latin-squares).
- **Projects and studies.** One server now runs many data collections at once. A *project*
  (`projects/<project>/project.yaml`: name, full name, kind, year, organiser, contact and defaults
  such as `n_required` and time limits) owns *studies* (`studies/<study>/study.yaml`: type
  `prolific`, `online` or `lab`, title, dates, Prolific study id, completion code), each with its
  own settings files and results. Every study is reached at `/s/<project>/<study>/play` (or `/app`,
  or with `?study=project/study`) without a restart; settings, scenarios, questionnaires and
  results resolve per session (study, then project, then the settings folder). Results rows,
  questionnaire answers, events and recordings gain `project` and `study` columns. Online studies
  take participant ids from `?pid=` / `?participant=`, lab studies session codes from `?code=`, and
  both end with the study's completion link or end page. Consent, welcome, title and questionnaire
  texts may use `{{variables}}` (`{{project_full_name}}`, `{{n_required}}`, …); consent is recorded
  per study with a hash of the text, so a new study or a changed text asks again. New commands
  `hani2 project create|list|show`, `hani2 study create|list|show` (which prints the participant
  links) and `hani2 --study`, and admin API endpoints for projects, studies, settings layers and
  text previews. Experiments keep working unchanged as studies of the `default` project
  (`HANI2_EXPERIMENT`, `--experiment`, `hani2 experiment`, the same folders and files). See
  [Project management](guide/project-management.md).
- **Human, Assistant and Opponent.** The three parties of a negotiation now have the same names
  everywhere (interface, admin console, docs, CLI help, messages, scenario texts and prompts): the
  *human* (the participant), the *Assistant* (the AI helper that advises the human and can act for
  them) and the *opponent* (the other side). The relabelled side names default to `You` and
  `Opponent`, and scenario texts say "Opponent Utility Function" and "your opponent". The guide
  page is now [Assistant](guide/assistant.md) and the tutorial [Write an Assistant](tutorials/assistant.md).
  New names, with the old names kept working as aliases:
    - `hani2 --assistant` / `--no-assistant` and `hani2 experiment create --assistant` /
      `--no-assistant` (old names `--support-agent` / `--no-support-agent`, hidden from the help);
    - `HANI2_ASSISTANT` / `HANI2_ASSISTANT_CLASS` (old names `HANI2_SUPPORT_AGENT` /
      `HANI2_SUPPORT_AGENT_CLASS`, still read; the new ones win);
    - `assistant_settings.json` (old name `support_agent_settings.json`, still read). Layers, lowest
      first: bundled default, settings folder old file, settings folder new file, experiment old
      file, experiment new file. The admin console saves the new file, `hani2 setup` keeps an
      existing old file and does not add a new one over it, and the admin settings kind is
      `assistant` (old name `support_agent`);
    - `from hani2.assistant import Assistant` (old name `from hani2.support_agent import
      SupportAgent`, the same class; `hani2.assistant.runtime`, `.settings`, … are the same modules);
      `load_assistant_settings`, `assistant_mode`, `create_assistant_for` and friends next to their
      old names;
    - the autopilot driver `Assistant` (old name `Support Agent`, still accepted in settings);
    - `make_session(opponent=..., assistant_settings=...)` (old names `partner=` and `support_settings=`).

  Stored names do not change, so old recordings, results and evaluations still load: result columns
  such as `support_agent_used`, event types and their fields, session snapshot keys, capability keys,
  LLM function and WebMCP tool names, and the scenario values `human` / `agent`.
- **Scenario catalog script.** `scripts/make_scenario_catalog.py` writes the
  [scenario catalog](guide/scenario-sets.md); run it again when scenario texts change.

- **Tool help.** Every tool has a `help` text (Markdown) saying what it does and how it works. Participants open it with the new **?** button next to a pane's tabs (and in an enlarged tool), and the Assistant reads it at the top of `read_tool`. All built-in tools have one.
- **Easy tool registration.** Tool files in `$HANI2_HOME/tools` are loaded automatically and re-read when they change; more folders come from `env.json` → `tools.paths`, and `hani2 --tools` / `tools.extra` now also take folders and whole `.py` files. New `register_tool` decorator and the `hani2 tools list | path | new` commands.
- **LLM tools.** `LLMTool` turns a prompt into a working tool (button, background call, errors, Markdown answer); `Tool.ask_llm()`, `Tool.transcript()` and `hani2.llm_service.complete()` help write your own. New example tools: Summary and Ask the AI. The Assistant's `use_tool` waits for such a tool to finish, so it gets the answer.
- **Tutorial.** The tools tutorial now covers the tools folder, LLM tools, help texts and the ways to register a tool.
- **Scenario sets**: named, ordered lists of scenario types in `scenario_sets.yaml` (editable under
  *Texts*). The bundled sets are `HAN2026` (Trade, Island, Grocery; the default), `MIT2025`,
  `PieArena2026`, `ANL` (all years) with `ANL2010`, `ANL2011`, `ANL2012`, `ANL2013`, `ANL2025` and
  `ANL2026`, `IAGO`, the short list `HAN2027`, and `HI2027` and `ANAC2027`, which are made of
  other sets (a set can list sets as well as types; duplicates are dropped); `Custom` is `scenario_order.txt`.
  Choose the set with `hani2 --scenario-set NAME` (`HANI2_SCENARIO_SET`), `env.json` →
  `negotiation` → `scenario_set`, or, as an admin, in the settings drawer or on the start screen.
  `hani2 sets` lists them; `hani2 generate --set NAME` generates a set's pools.
- **16 new scenario types** adapted from the MIT AI Negotiation Competition, PieArena MBA cases, ANAC
  Automated Negotiation League domains and IAGO item splits: Furniture, Lease, Consulting, JobOffer,
  License, HomeRepair, Supply, Acquisition, Chores, Energy, HealthFund, UsedCar, CityTrip,
  LaborContract, Resources and Estate. Each has a fixed story and draws new utility functions (and
  hints) every time, within an opposition band.
- **Scenario templates in YAML.** Every one of the 16 new types now has a template folder in the
  standard format (`sample_scenarios/Default/<Type>/`: `<Type>.yml`, one file per role,
  `_info.yaml`), like Trade, Island and Grocery. The texts, issues and roles are read from it with
  `Story.from_folder`; Python only draws the variations. `hani2 setup` copies all templates to
  `Examples`.
- **Writing scenarios by hand**: `hani2 scenario new TYPE DEST` copies a template (or, with
  `--generate`, a seeded draw) to edit; `hani2 scenario check PATH` validates folders and pools,
  proves that they load back unchanged, and `--fill-hints` adds the computed hints.
- **Reproducible pools**: `hani2 generate --seed` now fixes every scenario (the same seed, type and
  slot always give the same scenario). Scenarios are saved with one info file and no stale role
  files or load paths, so saving a loaded scenario writes the same files.
- **Strict scenarios** (opt in per project or study: `strict_scenarios: true` in `project.yaml` or
  `study.yaml`, or *Strict scenarios* under *Projects* in the console): only saved scenarios are
  served; a missing pool, a missing named scenario or a broken scenario folder is an error instead of
  a generated scenario or a bundled sample. `hani2 sets` shows how many saved scenarios each type has
  and flags the types a strict study cannot serve.
- **Sample scenarios fixed**: the Trade, Island and Grocery samples now match their generators (role
  names `Buyer`/`Seller` and `agent`/`human`, the generators' issue names, normalized utilities, issue
  descriptions that show), and their `display.py` files use the built-in displays (the Grocery one
  printed every offer to the console and used an undefined name).
- **Your own scenario types**: write a `Story` (issues, roles, texts and one function per role that
  draws its preferences) or any `maker(index)`, and register it from `<settings>/scenario_types/*.py`
  or `hani2 --scenario-types file.py`. `hani2 --scenarios FOLDER` serves saved scenarios from a folder.
- **Role assignment rules** (`role_rule`): `auto` (the scenario's suggested role), `index`, `roles`
  (preferred role names), `alternate` and `random`. A role named `human` always goes to the
  participant. Pools now cache the utility inverse of every role.

- **Recording and replay**: every negotiation is recorded completely (screens, pointer, clicks,
  keys, local UI state, every message and action with who took it, assistant chat, suggestions and
  function calls, language-model calls with tokens and cost) in a compact `.hrec` file, and can be
  replayed exactly in the new replay tool (`/replay`, `hani2 replay open`), with a fidelity check
  against the participant's screen.
- **Evaluation metrics** for recordings: hard (outcome, optimality, length, LLM usage, move types
  and theory of mind, timing, activity, use of the assistant, engagement flags, assistant
  interaction), subjective (questionnaire scales) and language-model judged (assistant, opponent,
  human, assertions, error review); group comparisons with scenario-balanced means and pass^k.
  `hani2 replay evaluate | compare | list | show | export | metrics`.
- An evaluation questionnaire (UEQ, TAM, intention to use, opponent perception):
  `HANI2_PER_NEG_YAML=evaluation`. Questions can carry `scale`, `reverse` and
  `requires: support_agent`.
- Charts appear at once when a negotiation starts: the charting library is fetched while the app
  loads (not when the first chart is shown), and the app's files are sent gzip-compressed
  (the charting library shrinks from 4.8 MB to 1.5 MB) and cached by the browser for a year.

## 0.1.0 (2026-11-17)

First release. See [Features](features.md) for the full list with links.

**Platform**

- A FastAPI server and a React web app shipped pre-built in the wheel; one port serves the logged-in app (`/app`), the playground (`/play`), the admin console (`/admin`) and the API, with live updates over a WebSocket.
- `pip install hani2` on Python 3.11 to 3.15 (Linux, macOS, Windows).
- Tools are computed only when visible, in their own worker threads; charts draw when the browser is idle.

**Participants**

- Negotiation desk: offer on the table, counter-offer editor (three columns for large scenarios), gauges with a no-deal marker, a conversation-style history, confirmation dialogs.
- Full, simple and focus views; drag-to-resize panes; enlarge any tool into a window or the full screen and put it back; tablet (landscape and portrait) and phone layouts.
- Your Preferences tool comes into view when a negotiation starts.
- With an assistant present, `human` / `agent` scenario values are shown as *You* / *Partner* (`names` in `env.json`); stored results keep the original values.

**Tools**

- Thirteen built-in tools, including the Negotiation Plot (Pareto frontier, Nash and Kalai points) and Opponent Preferences; admins can open admin-only tools to everyone.
- Preferences views for most negmas utility-function types, extensible by registration.
- Tools are Python classes with a declarative component API (`hani2.tools.ui`), registered in `env.json`, with `hani2 --tools`, or through the `hani2.tools` entry point; `timing = "agent"` for tools only a support agent adds.

**Support agent**

- Chat, status board, notifications, highlights and notes, layout control, custom panels, filling and sending offers, accepting and ending; sixteen capabilities and three autonomy levels.
- Finds, reads and uses the participant's tools, and adds tools during the session (`SupportAgent.tools`, the `toolbox` setting, registered tools); tool actions follow the agent's own permissions.
- Ten tutorial levels, from an echo bot to an agent that brings and uses tools.
- Autopilot: the support agent or any negotiator plays the human's seat.

**Competitions and studies**

- `--no-support-agent` (Human-Agent Negotiation), `--support-agent on|off|auto|<class or file.py:Class>` (Hybrid Intelligence), `--opponents`, `--tools`, and the same choices for `hani2 experiment create`.
- Experiments, per-negotiation questionnaires, results CSV files (with the layout used), an SQLite event log with analytics, and a Prolific flow with practice rounds and completion links.
- Opponents from negmas, Genius and negmas-llm, group tokens, group files and per-link pools.
- Password, GitHub and Google login, or none; consent forms; `hani2 users`.
- Any litellm provider or Ollama for the assistant and LLM opponents.
- WebMCP tools for browser AI agents.
- `hani2.testing.make_session` for headless tests of tools and agents.
