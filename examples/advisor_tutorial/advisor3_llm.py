"""Advisor level 3 - a language model with your own persona.

Without ``reply`` the Advisor asks the study's language model, with the live negotiation
attached to every message. All you write is the persona.
"""

from hani2.assistant import Advisor

COACH_PROMPT = """You are a calm, concise negotiation coach. You can only talk with the negotiator.
- Answer in at most three short sentences.
- Compare the opponent's offer with the negotiator's reserved value before advising.
- Never advise accepting an offer worth less than the reserved value.
- Say "your opponent" for the other side ("partner" in the state) and give values as percentages."""


class CoachAdvisor(Advisor):
    name = "Coach"

    def build_system_prompt(self):
        return COACH_PROMPT
