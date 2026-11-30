"""Advisor level 5 - answer with a chart: what each of the opponent's offers was worth to you."""

from hani2.assistant import Advisor


class ChartAdvisor(Advisor):
    def reply(self, text):
        theirs = [h for h in self.context()["history"] if h["by"] == "partner" and h["utility"] is not None]
        if not theirs:
            return "No offers from your opponent yet: ask me again after their first one."
        chart = {
            "data": [{"type": "scatter", "mode": "lines+markers", "name": "Their offers",
                      "x": list(range(1, len(theirs) + 1)), "y": [h["utility"] for h in theirs]}],
            "layout": {"yaxis": {"title": {"text": "Worth to you"}, "tickformat": ".0%", "range": [0, 1]},
                       "xaxis": {"title": {"text": "Their offer"}, "dtick": 1}},
        }
        self.say("Here is what each of their offers was worth to you:", chart=chart,
                 caption="Rising means they are conceding.")
        return None  # the chart is the answer
