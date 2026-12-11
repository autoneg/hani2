HANI2 0.4.0: two types of Assistant (the new Advisor and the full Copilot), pictures and charts in
the chat, simulated past negotiations, and per-model settings and token costs.

```bash
pip install -U hani2
hani2
```

Highlights:

- **Advisor and Copilot.** A project or study sets `assistant_type`. A `copilot` is the full
  Assistant as before. An `advisor` only talks with the participant, on a fixed screen that is the
  same for everyone. A study runs only Assistants of its type and refuses the other with a clear
  error. You can set the type in the console, in study.yaml or project.yaml, or with
  `hani2 --assistant-type advisor`.
- **`Advisor`, a new base class** (`from hani2.assistant import Advisor`). Override `reply`,
  `on_start`, `on_turn` or `on_end` and return the text. It can call `say`, `notify`, `ask`,
  `set_offer`, `set_message`, `context` and `ask_llm`. Without overrides it chats through a
  language model, and the built-in Advisor comments on each offer the participant receives. The new
  *Build an Advisor* tutorial has five short levels. The old tutorial is now *Build a Copilot*.
- **Pictures and charts in the chat.** `say` and `post` take `image=` and `chart=` (a Plotly or
  Matplotlib figure), and the language model has `send_chart`.
- **Lifecycle hooks for every Assistant.** `on_start`, `on_turn` and `on_end` now work for every
  Assistant. With the `starting_offer` ability, `on_turn` may set the offer and message the
  participant's turn starts with.
- **The function index.** A Copilot's language model gets the core functions in full and a one-line
  index of the rest, which makes prompts much shorter. To get the old behaviour back, set
  `function_schemas: all`. A prompt budget (compact state, recent snapshots, short descriptions)
  trims prompts further.
- **Simulated past negotiations** give the Assistant knowledge the human lacks. There are six
  independent conditions (similarity of preferences, who negotiated). Generate them with
  `hani2 generate --past` or in the scenario explorer.
- **Models.** Every model entry has a settings panel: thinking, effort, temperature and the usual
  parameters. HANI2 first checks which settings the model accepts, and a setting the model refuses
  never breaks a call.
- **LLM cost** is reported as input, output, cached, reasoning and cache-write tokens, overall and per
  role, plus output tokens per second. A metric that cannot be evaluated leaves its columns empty
  instead of failing the evaluation.
- `make_session(assistant_type=...)` runs headless sessions of either type, for testing
  submissions.

Full changelog: https://autoneg.github.io/hani2/changelog/
