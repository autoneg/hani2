"""Advisor level 2 - read the live negotiation and judge the opponent's offer (no language model)."""

from hani2.assistant import Advisor


class RulesAdvisor(Advisor):
    def reply(self, text):
        ctx = self.context()
        offer = ctx["partner_offer"]
        if offer is None:
            return "Your opponent has not made an offer yet."
        worth, reserved = ctx["partner_offer_utility"], ctx["reserved_value"]
        verdict = "worse than no deal: do not accept it" if worth < reserved else "better than no deal"
        offer_text = ", ".join(f"{issue}: {value}" for issue, value in offer.items())
        return f"Their offer ({offer_text}) is worth **{worth:.0%}** to you, {verdict}."
