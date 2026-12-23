HANI2 0.4.1: any agent that runs in a NegMAS tournament runs as an opponent, and negotiations always
end at their time limit.

```bash
pip install -U hani2
hani2
```

Highlights:

- **Tournament agents run unchanged.** Agents that declare `__call__(self, state, **kwargs)` or
  `__call__(self, state)`, and agents that return their message as a plain string, no longer fail on
  their first turn. Their responses and offers do not change.
- **A negotiation always ends at its time limit**, counted from the participant's countdown, even when
  the participant moves first and does nothing.
- **Admins play under the same time and round limits as participants** by default. They can change both
  in the admin settings.
- **No lost actions.** An action taken just as the previous step was finishing is no longer dropped.
- **Admins playing as a participant** are never paired with themselves, and a new click on Play opens a
  new round.

Full changelog: https://autoneg.github.io/hani2/changelog/
