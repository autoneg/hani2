"""Advisor level 1 - the smallest Advisor: answer every message (no language model)."""

from hani2.assistant import Advisor


class EchoAdvisor(Advisor):
    def reply(self, text):
        return f"You said: {text}"
