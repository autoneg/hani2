# Build an Advisor

An **Advisor** is an Assistant that only talks with the participant. It answers their messages and
can speak up on its own, with text, pictures, charts, questions and notifications. It never
changes the screen and never sends, accepts or ends: the participant does all of that. The most it
does to the negotiation is fill in an offer for the participant to check and send. This
tutorial builds one in five short steps.

!!! info "Advisor or Copilot?"
    A study runs one of two types of Assistant (see [Assistant types](../guide/assistant-types.md)):

    - an **Advisor**, the subject of this page: an AI assistant to talk to;
    - a **Copilot**, a full negotiation support system that can also fill and send offers,
      highlight the screen, change the layout and use tools. [Build a Copilot](assistant.md)
      covers it.

    If you are not sure which to build, start here. Everything an Advisor does, a Copilot can do too.

## The Advisor's screen

In an Advisor study every participant sees the same screen:

- on the left, the negotiation history with the offer area under it;
- on the right, the scenario information (**Preferences**, **Scenario Info** and, when the study
  offers it, **My Results**) above your Advisor's chat.

![The Advisor's screen: the history and the offer area on the left, the scenario information above the chat on the right](../assets/screens/advisor-level2.png)

The participant cannot rearrange it, and there are no other tools. So the only thing that differs
from one Advisor to the next is what it says, and when.

## What you write

An Advisor is a Python class. Everything is optional:

| You override | It is called | Return |
|---|---|---|
| `reply(text)` | when the participant sends a message | the answer, or `None` |
| `on_start(state)` | when the negotiation starts | a message, or `None` |
| `on_turn(state)` | when it is the participant's turn (the opponent just answered) | a message, a `TurnReply` (a message, the starting offer and the message to the opponent, all at once), or `None` |
| `on_end(state)` | when the negotiation ends | a message, or `None` |

`state` is the live negotiation, the same as `self.context()`; leave it out (`def on_turn(self)`)
if you do not need it. What you return is posted in the chat. To do more, call these:

| You call | It does |
|---|---|
| `self.context()` | returns the live negotiation (the offers, what they are worth to the participant, the time left) |
| `self.say(text, image=..., chart=...)` | posts a chat message, optionally with a picture or a chart |
| `self.notify(text)` | pops up a notification |
| `self.ask(question, options)` | asks in the chat with answer buttons and waits for the answer |
| `self.ask_llm(prompt)` | sends one prompt to the study's language model and returns its answer |
| `self.set_offer(values)`, `self.set_message(text)` | fill in the participant's offer (`{issue: value}`) or message to the opponent, when they ask; never sent |

If you override nothing, the Advisor chats through a language model and sees the live
negotiation with every message.

## Level 0: set up

Install HANI2 and create the settings folder:

```bash
pip install hani2
hani2 setup
```

Get the example files:

```bash
git clone https://github.com/autoneg/hani2
cd hani2/examples/advisor_tutorial
```

To run one level, pass its file and class to `--assistant`:

```bash
hani2 --page play --assistant advisor1_echo.py:EchoAdvisor
```

Your browser opens the playground. Press **Start negotiation** and type in the chat on the right.
An Advisor class starts the server in Advisor mode by itself (`--assistant-type advisor` does the
same for any Advisor). Restart the server after every change to your code.

## Level 1: answer every message

```python
--8<-- "examples/advisor_tutorial/advisor1_echo.py"
```

Type "hi" and the Advisor answers "You said: hi".

![The level 1 Advisor answering](../assets/screens/advisor-level1.png)

`reply` runs on a worker thread, so it may take as long as it needs without freezing the page.

**Try this:** add `name = "Echo"` to the class and watch the chat's title change.

## Level 2: read the negotiation

`self.context()` returns the live negotiation as a dictionary. This Advisor judges the opponent's
latest offer.

```python
--8<-- "examples/advisor_tutorial/advisor2_rules.py"
```

Start a negotiation, wait for the opponent's offer and ask anything.

![The level 2 Advisor judging the opponent's offer](../assets/screens/advisor-level2.png)

The keys you will use most:

| Key | What it holds |
|---|---|
| `partner_offer` | the opponent's latest offer, `{issue: value}` (`None` before their first offer) |
| `partner_offer_utility` | what that offer is worth to the participant, from 0 to 1 |
| `reserved_value` | what no deal is worth to the participant |
| `history` | the recent offers: `{"by": "you" or "partner", "offer", "message", "utility"}` (old name) |
| `relative_time` | how much of the negotiation has passed, from 0 to 1 |
| `issues` | the issues and their possible values |
| `result` | the outcome once the negotiation has ended |

(`partner` is the stored name of the opponent; old name.) Numbers the participant may not know in this
study are left out, as `None`.

**Try this:** also say how many offers the opponent has made so far, from `ctx["history"]`.

## Level 3: a language model with your persona

Drop `reply` and the Advisor asks the study's language model. Every message reaches the model with
the live negotiation attached, so you only write the persona.

```python
--8<-- "examples/advisor_tutorial/advisor3_llm.py"
```

The default model is `qwen3:4b-instruct` on a local [Ollama](https://ollama.com) server
(`ollama pull qwen3:4b-instruct`). [Language models](../guide/llms.md) explains how to use another one.

![The level 3 Advisor answering in its own persona](../assets/screens/advisor-level3.png)

The model can also ask the participant a question with answer buttons, pop up a notification and
draw a chart in the chat; it decides when.

**Try this:** ask "Draw me a chart of what their offers were worth to me".

## Level 4: speak up on your own

An Advisor does not have to wait to be asked. Return a message from `on_start`, `on_turn` or
`on_end`, call `notify` for a notification, and `ask` for a question with buttons.

```python
--8<-- "examples/advisor_tutorial/advisor4_speak_up.py"
```

When you press **Start negotiation**, the Advisor asks how hard to push:

![The level 4 Advisor asking a question with answer buttons](../assets/screens/advisor-level4-question.png)

Then, on each of your turns, it pops up a notification when the opponent's offer is good enough.
When the negotiation ends it says how it went.

![A notification from the level 4 Advisor](../assets/screens/advisor-level4.png)

`ask` waits for the answer (the participant may also type one) and returns `None` when nobody
answers within three minutes. Always handle `None`.

**Try this:** in `on_end`, ask "Was my advice useful?" with "Yes" and "No".

### Start the participant's turn with an offer

`on_turn` can also choose the offer the participant's action panel starts with, and the message to
the opponent, together with what it says in the chat:

```python
from hani2.assistant import Advisor, TurnReply


class StartingAdvisor(Advisor):
    def on_turn(self, state):
        theirs = state["partner_offer"]  # the opponent's offer (None when the participant opens)
        if theirs is None:
            return None
        return TurnReply(say="I started your offer from theirs; adjust it before sending.", offer=theirs)
```

The admin must grant the `starting_offer` ability (off by default). Without it, or when `on_turn`
returns no offer or answers after `starting_offer_wait` seconds (default 5), the panel starts as
usual: the participant's last offer, else their best one. The participant still sends the offer
themselves.

## Level 5: answer with a chart

`say` takes a chart: a [Plotly](https://plotly.com/python/) figure, or the same as a plain
dictionary, or a Matplotlib figure. `image=` takes a picture file instead (pictures are embedded in the message, never loaded from
another site).

```python
--8<-- "examples/advisor_tutorial/advisor5_charts.py"
```

Play a few rounds, then ask "How are their offers moving?".

![The level 5 Advisor answering with a chart](../assets/screens/advisor-level5.png)

`say` can also show tables and other display components from `hani2.tools.ui`, through
`components=[ui.table(rows)]`. Buttons and inputs are left out: for a choice, use `ask`.

**Try this:** add a second series with the participant's own offers (`h["by"] == "you"`).

## Testing offline

`hani2.testing.make_session` builds a whole negotiation without a browser. Pass
`assistant_type="advisor"`:

```python
from hani2.testing import make_session


def test_my_advisor():
    s = make_session(agent_class="advisor2_rules:RulesAdvisor", assistant_type="advisor")
    s.start()
    s.wait_for_turn()
    s.user_chat("what do you think?")
    s.wait_agent_idle()
    assert "worth" in s.chat[-1]["text"]
```

Run it from the folder that holds your Advisor, so that `advisor2_rules` can be imported.

## What you built

An Advisor answers (`reply`), reads the negotiation (`context`), uses a language model with your
persona, speaks up on its own (`on_start`, `on_turn`, `on_end`, `notify`, `ask`), shows charts
(`say`) and fills in offers for the participant to send (`set_offer`, `TurnReply`). That is all an
Advisor can do, and all it needs.

- [Assistant types](../guide/assistant-types.md) explains how a study runs Advisors.
- The [Assistant guide](../guide/assistant.md) lists every setting, including the language model,
  unprompted turns and who knows what.
- [Build a Copilot](assistant.md) goes further: an Assistant that also acts and shapes the screen.

## Troubleshooting

- **"... is a Copilot, but this study runs Advisors"**: your class does not subclass `Advisor`.
  Import it with `from hani2.assistant import Advisor`.
- **"... is an Advisor, but this study runs Copilots"**: start the server with
  `--assistant-type advisor`, or set `assistant_type: advisor` for the study.
- **"Assistant error" in the chat at level 3**: no language model answers. Start Ollama, or see
  [Language models](../guide/llms.md).
- **Nothing changes after an edit**: restart the server. Each session creates its Advisor once.
