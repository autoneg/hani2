"""Advisor level 4 - speak up on its own: a question at the start, a nudge on each turn, a debrief.

Return text from ``on_start``, ``on_turn`` or ``on_end`` to post it in the chat; ``notify`` pops
up a notification; ``ask`` asks with answer buttons and waits for the answer.
"""

from hani2.assistant import Advisor


class SpeakUpAdvisor(Advisor):
    target = 0.7  # the share of the best deal to aim for

    def on_start(self):
        answer = self.ask("How hard do you want to push?", ["Gently", "Firmly"])
        self.target = 0.4 if answer == "Gently" else 0.7
        return f"Got it. I will tell you when an offer is worth at least {self.target:.0%} to you."

    def on_turn(self):
        ctx = self.context()
        worth = ctx["partner_offer_utility"]
        if worth is not None and worth >= self.target:
            self.notify(f"This offer is worth {worth:.0%} to you: consider accepting it.", "success")
        return None  # nothing for the chat this time

    def on_end(self):
        result = self.context()["result"] or {}
        return "A deal! Well done." if result.get("agreement") else "No deal this time."
