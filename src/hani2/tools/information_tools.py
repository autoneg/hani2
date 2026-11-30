"""Tools for what only the human knows in a negotiation (see :mod:`hani2.information`).

* :class:`PastNegotiationsTool` lists the past negotiations the human holds and
  shows any one of them offer by offer.
* :class:`MarketResearchTool` shows the market research when the human is
  given it.
* :class:`RelatedNegotiationsTool` explores the past negotiations (admins only unless the
  ``past_negotiations.tool`` setting offers it to everyone).
* :class:`BriefingTool` shows the human's private briefings (instructions and
  limits that are not in their preferences) and what only they may do.

Both are offered only in rounds where the human has something to show, and the
Assistant cannot read them while the human and the Assistant know different things.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

from hani2.tools import ui
from hani2.tools.base import Tool
from hani2.tools.plotting import AGENT_COLOR, HUMAN_COLOR, base_layout

__all__ = ["BriefingTool", "PastNegotiationsTool", "MarketResearchTool", "RelatedNegotiationsTool"]


def _pct(v: Any) -> str:
    try:
        return f"{float(v):.0%}"
    except (TypeError, ValueError):
        return "—"


def _percent_formats(rows: list[dict], *cols: str) -> dict[str, str]:
    present = {k for r in rows for k in r}
    return {c: "percent" for c in cols if c in present}


def _holder_text(n_other: int, assistant_has: bool) -> str:
    if not n_other:
        return ""
    if not assistant_has:
        return ""
    return f" Your Assistant has {n_other} more that you cannot see; ask it what they show."


class BriefingTool(Tool):
    name = "Briefing"
    groups = ("information",)
    description = "Your private instructions for this negotiation."
    help = """
    **What it shows.** Instructions only you have, such as a limit set by someone you
    negotiate for ("your manager will not approve a rent above 3200"). They are not part of
    your preferences, and your Assistant does not see them unless you tell it.

    **How to use it.** Keep to them. If your Assistant suggests something that breaks one,
    tell it about the limit.
    """
    icon = "clipboard-list"
    pane = "upper"
    timing = "load"
    order = 2
    private_information = True

    def available(self) -> bool:
        st = self.information
        return bool(st.briefings_for("human") or st.human_only_issues or st.human_only_actions)

    def private_now(self) -> bool:
        return any(b["to"] == "human" for b in self.information.briefings)

    def view(self):
        from hani2.information import constraint_text

        st = self.information
        comps: list[ui.Component] = []
        for b in st.briefings_for("human"):
            items: list[ui.Component] = [ui.markdown(self.session.relabel_text(b["text"]) or b["text"])]
            limits = [t for t in (constraint_text(c) for c in b.get("constraints") or []) if t]
            if limits and any(t not in b["text"] for t in limits):
                items.append(ui.kv({f"Limit {k + 1}": t for k, t in enumerate(limits)}, title="Your limits"))
            note = "Your Assistant knows this too." if b["to"] == "both" else "Your Assistant does not know this."
            items.append(ui.text_block(note, muted=True))
            comps.append(ui.card(*items, title="Private briefing"))
        if st.human_only_issues or st.human_only_actions:
            rows = {}
            if st.human_only_issues:
                rows["Issues only you set"] = ", ".join(st.human_only_issues)
            if st.human_only_actions:
                rows["Only you can"] = st.decisions_text(include_issues=False)
            comps.append(ui.card(ui.kv(rows), ui.text_block("Your Assistant can suggest these, but only you decide.",
                                                            muted=True), title="Your decisions"))
        return comps or [ui.text_block("No private briefing in this negotiation.", muted=True)]


class PastNegotiationsTool(Tool):
    name = "Past Negotiations"
    groups = ("information",)
    description = "Earlier negotiations in this scenario between parties like you and your opponent."
    help = """
    **What it shows.** Records of earlier negotiations in this same scenario. The party in
    your role had preferences like yours, and its opponent preferences like your opponent's
    (how alike depends on the study). The table lists them; pick one to see every offer.

    **How to use it.** Look at what the opponent side usually ends up accepting, how fast it
    concedes and which deals were reached. Your Assistant may hold other records than you:
    ask it what they show.
    """
    icon = "history"
    pane = "upper"
    timing = "load"
    order = 3
    private_information = True

    def available(self) -> bool:
        return bool(self.information.human_past)

    def private_now(self) -> bool:
        st = self.information
        return any(pid not in st.assistant_past for pid in st.human_past)

    def view(self):
        from hani2.information import past_view

        st = self.information
        mine = st.held_by("human")
        if not mine:
            return [ui.text_block("You have no past negotiations in this scenario.", muted=True)]
        sess = self.session
        others = [i for i in st.assistant_past if i not in st.human_past]
        intro = (f"You have {len(mine)} past negotiation{'s' if len(mine) != 1 else ''} in this scenario."
                 + _holder_text(len(others), bool(others)))
        views = [past_view(sess, r) for r in mine]
        utilities = st.past_utilities("human")
        rows = []
        for v in views:
            row = {"Id": v["id"], "Result": v["agreement_text"] if v["result"] == "agreement" else "No agreement",
                   "Rounds": v["rounds"], "Your side played": v["styles"]["your_side"],
                   "Opponent played": v["styles"]["opponent"]}
            if utilities in ("own", "both"):
                row["Your side got"] = v["final_utilities"].get("your_side")
            if utilities == "both":
                row["Opponent got"] = v["final_utilities"].get("opponent")
            rows.append(row)
        ids = [v["id"] for v in views]
        sel = self.values.get("negotiation")
        if sel not in ids:
            sel = ids[0]
        chosen = next(v for v in views if v["id"] == sel)
        comps: list[ui.Component] = [
            ui.alert(intro, "info"),
            ui.table(rows, formats=_percent_formats(rows, "Your side got", "Opponent got"), sortable=True,
                     page_size=20, on_select="pick", selected=ids.index(sel)),
            ui.select("negotiation", ids, sel, label="Show negotiation"),
            *self._details(chosen, utilities),
        ]
        return comps

    def _details(self, v: dict[str, Any], utilities: str) -> list[ui.Component]:
        stats = [ui.stat("Result", "Agreement" if v["result"] == "agreement" else "No agreement"),
                 ui.stat("Rounds", v["rounds"])]
        if "your_side" in v["final_utilities"]:
            stats.append(ui.stat("Your side got", _pct(v["final_utilities"]["your_side"]),
                                 hint="by its own preferences"))
        if "opponent" in v["final_utilities"]:
            stats.append(ui.stat("Opponent got", _pct(v["final_utilities"]["opponent"]),
                                 hint="by its own preferences"))
        comps: list[ui.Component] = [ui.stats(*stats)]
        if v["result"] == "agreement":
            comps.append(ui.text_block(f"Agreement: {v['agreement_text']}"))
        if utilities in ("own", "both") and v["offers"]:
            fig = go.Figure()
            for side, color, label in (("your side", HUMAN_COLOR, "Your side"), ("opponent", AGENT_COLOR, "Opponent")):
                pts = [o for o in v["offers"] if o["by"] == side]
                key = "utility_your_side"
                if pts and any(o.get(key) is not None for o in pts):
                    fig.add_trace(go.Scatter(x=[o["step"] for o in pts], y=[100 * float(o[key]) for o in pts],
                                             mode="lines+markers", name=f"{label}'s offers", line=dict(color=color)))
            fig.update_layout(**base_layout(240, xaxis_title="Round", yaxis_title="Worth to your side (%)"))
            comps.append(ui.card(ui.plot(fig), title="How the offers moved"))
        offer_rows = []
        for o in v["offers"]:
            r = {"Round": o["step"], "By": "Your side" if o["by"] == "your side" else "Opponent", "Offer": o["text"]}
            if "utility_your_side" in o:
                r["Worth to your side"] = o["utility_your_side"]
            if "utility_opponent" in o:
                r["Worth to opponent"] = o["utility_opponent"]
            offer_rows.append(r)
        comps.append(ui.card(ui.table(offer_rows, formats=_percent_formats(offer_rows, "Worth to your side", "Worth to opponent"),
                                      sortable=False, page_size=50), title=f"Every offer of {v['id']}",
                             collapsible=True, collapsed=False))
        return comps

    def on_action(self, action: str, payload: dict[str, Any]) -> None:
        if action == "pick":
            row = payload.get("row") or {}
            if row.get("Id"):
                self.values["negotiation"] = row["Id"]
                self.refresh()


class MarketResearchTool(Tool):
    name = "Market Research"
    groups = ("information",)
    description = "What a market study says about the preferences of parties in this scenario."
    help = """
    **What it shows.** Typical preferences of parties in this scenario, from a study of many
    comparable negotiators: which issues usually matter most to them, which option of each
    issue they most often like best, the deal they would like most and what they usually get
    without an agreement.

    **How to use it.** It describes parties *like* your opponent, not your opponent itself:
    use it as a first guess and check it against the offers you receive.
    """
    icon = "chart-pie"
    pane = "upper"
    timing = "load"
    order = 4
    private_information = True

    def available(self) -> bool:
        return self.information.human_market

    def private_now(self) -> bool:
        return self.information.human_market and not self.information.assistant_market

    def view(self):
        from hani2.information import market_view

        mv = market_view(self.session) if self.information.human_market else None
        if not mv:
            return [ui.text_block("No market research for this scenario.", muted=True)]
        comps: list[ui.Component] = [ui.text_block(f"Based on {mv['based_on']}.", muted=True)]
        if mv.get("notes"):
            comps.append(ui.card(ui.markdown(str(mv["notes"]), size="sm"), title="Notes"))
        for key, title in (("opponent", "Parties like your opponent"), ("your_side", "Parties in your role")):
            rec = mv.get(key)
            if not rec:
                continue
            items: list[ui.Component] = []
            if rec.get("issue_weights"):
                rows = [{"Issue": k, "Typical weight": w["mean"], "Spread (±)": w["spread"],
                         "Usually best option": str((rec.get("favourite_options") or {}).get(k, {}).get("option", "")),
                         "How often": (rec.get("favourite_options") or {}).get(k, {}).get("share")}
                        for k, w in sorted(rec["issue_weights"].items(), key=lambda kv: -kv[1]["mean"])]
                items.append(ui.table(rows, formats={"Typical weight": "percent", "Spread (±)": "percent",
                                                     "How often": "percent"}, sortable=False))
            if rec.get("likely_best_deal"):
                items.append(ui.kv({k: str(v) for k, v in rec["likely_best_deal"].items()}, title="Their most likely best deal"))
                if rec.get("likely_best_deal_text"):
                    items.append(ui.text_block(f"In words: {rec['likely_best_deal_text']}", muted=True))
            vd = rec.get("value_on_disagreement") or {}
            if vd:
                rng = vd.get("range") or [None, None]
                items.append(ui.stat("Value on disagreement", _pct(vd.get("typical")),
                                     hint=f"usually between {_pct(rng[0])} and {_pct(rng[1])}"))
            if rec.get("notes"):
                items.append(ui.markdown(str(rec["notes"]), size="sm"))
            comps.append(ui.card(*items, title=title))
        return comps


class RelatedNegotiationsTool(Tool):
    """Explore the past negotiations of this scenario: a summary of each, its whole history as
    a chat or in a plot, the conditions they were generated under and how alike each past
    party's preferences are to this negotiation's (see :mod:`hani2.past_negotiations`).

    Only admins get it unless ``information.past_negotiations.tool`` is ``everyone`` (in env.json,
    a project or a study). Admins see every record with the opponent's utilities and values on
    disagreement; a participant sees the records they hold, without the opponent's side unless
    ``tool_opponent`` is on (the plot is then of the offers' worth to their side and of the
    options offered). The Assistant reading it sees only what it holds, never the opponent's side.
    """

    name = "Related Negotiations"
    groups = ("information",)
    description = "Explore earlier negotiations in this scenario: results, every message, and how alike the parties were."
    help = """
    **What it shows.** Earlier negotiations in this same scenario. The table sums each one up:
    who negotiated, how it ended, what your side got and how alike your side's preferences were
    to yours (1: the same ranking of deals, 0: unrelated). Pick one to read it as a chat or see
    it in a plot. *How they were generated* says how the past parties relate to you and your
    opponent.

    **How to use it.** Look at what opponents like yours accepted, how fast they conceded and
    which offers they repeated. Records whose preferences are most like yours tell you most.
    """
    icon = "messages-square"
    pane = "upper"
    timing = "load"
    order = 3
    private_information = True

    # -- who sees what -------------------------------------------------------- #
    def _viewer(self) -> str:
        sess = self.session_state.get("_session")
        try:
            return sess.current_viewer() if sess is not None else "human"
        except Exception:  # noqa: BLE001
            return "human"

    def _settings(self) -> dict:
        return self.information.settings.get("past_negotiations") or {}

    def _offered(self) -> bool:
        return self.is_admin or self._settings().get("tool") == "everyone"

    def _records(self) -> list[dict[str, Any]]:
        st = self.information
        if self._viewer() == "assistant":
            return st.held_by("assistant")
        return list(st.past) if self.is_admin else st.held_by("human")

    def _show_opponent(self) -> bool:
        if self._viewer() == "assistant":
            return False
        return self.is_admin or bool(self._settings().get("tool_opponent"))

    def available(self) -> bool:
        st = self.information
        return self._offered() and (st.past_pending or bool(self.is_admin and st.past) or bool(st.human_past))

    def private_now(self) -> bool:
        st = self.information
        shown = [r["id"] for r in (st.past if self.is_admin else st.held_by("human"))]
        return self._show_opponent() or any(pid not in st.assistant_past for pid in shown)

    # -- the view ------------------------------------------------------------- #
    def view(self):
        from hani2.past_negotiations import conditions_text

        st = self.information
        recs = self._records()
        opp = self._show_opponent()
        comps: list[ui.Component] = []
        if st.past_pending:
            comps.append(ui.alert("The past negotiations are being played; they appear here when they are ready.", "info"))
        cond = conditions_text(st.past_conditions)
        if cond:
            comps.append(ui.card(ui.kv({k[0].upper() + k[1:]: v for k, v in cond.items()}),
                                 title="How they were generated", collapsible=True, collapsed=not self.is_admin))
        if not recs:
            if not st.past_pending:
                comps.append(ui.text_block("No past negotiations to show.", muted=True))
            return comps
        own = st.human_role
        rows = []
        for r in recs:
            other = st._other_role(r)
            agents = r.get("agents") or {}
            row: dict[str, Any] = {
                "Id": r["id"],
                "Result": "Agreement" if r.get("agreement") else "No agreement",
                "Rounds": r.get("steps"),
                "Your side": _agent(agents.get(own)) or (r.get("styles") or {}).get(own, ""),
                "Opponent": _agent(agents.get(other)) or (r.get("styles") or {}).get(other, ""),
            }
            if st.past_utilities("human" if self._viewer() != "assistant" else "assistant") != "none":
                row["Your side got"] = (r.get("utilities") or {}).get(own)
            row["Like your preferences"] = (r.get("similarity") or {}).get(own)
            if opp:
                row["Opponent got"] = (r.get("utilities") or {}).get(other)
                row["Opponent like this opponent"] = (r.get("similarity") or {}).get(other)
                row["Your side's no-deal"] = (r.get("reserved_values") or {}).get(own)
                row["Opponent's no-deal"] = (r.get("reserved_values") or {}).get(other)
            rows.append(row)
        ids = [r["id"] for r in recs]
        sel = self.values.get("negotiation")
        if sel not in ids:
            sel = ids[0]
        rec = next(r for r in recs if r["id"] == sel)
        as_ = self.values.get("show_as") or "Chat"
        comps += [
            ui.table(rows, formats={**_percent_formats(rows, "Your side got", "Opponent got", "Your side's no-deal",
                                                       "Opponent's no-deal"),
                                    **{c: "float" for c in ("Like your preferences", "Opponent like this opponent")}},
                     sortable=True, page_size=20, on_select="pick", selected=ids.index(sel)),
            ui.row(ui.select("negotiation", ids, sel, label="Negotiation"),
                   ui.radio("show_as", ["Chat", "Plot"], as_, label="Show as")),
            *(self._chat(rec, opp) if as_ == "Chat" else self._plot(rec, opp)),
        ]
        return comps

    def _who(self, rec: dict, by: str) -> str:
        return "Your side" if str(by) == self.information.human_role else "Opponent"

    def _chat(self, rec: dict, opp: bool) -> list[ui.Component]:
        from hani2.information import _offer_text

        st = self.information
        own, other = st.human_role, st._other_role(rec)
        sess = self.session
        utilities = st.past_utilities("assistant" if self._viewer() == "assistant" else "human")
        lines = []
        for o in rec.get("offers") or []:
            who = self._who(rec, o.get("by"))
            mine = who == "Your side"
            parts = [f"**Round {int(o.get('step') or 0) + 1} · {who}**"]
            if o.get("offer") is not None:
                worth = []
                u = o.get("utilities") or {}
                if utilities != "none" and u.get(own) is not None:
                    worth.append(f"your side {_pct(u[own])}")
                if opp and u.get(other) is not None:
                    worth.append(f"opponent {_pct(u[other])}")
                parts.append(f"offers {_offer_text(sess, o['offer'], mine)}" + (f" ({', '.join(worth)})" if worth else ""))
            if o.get("text"):
                parts.append(f"\n\n> {str(o['text']).strip()}")
            lines.append(" ".join(parts[:2]) + "".join(parts[2:]))
        end = (f"**Agreement:** {_offer_text(sess, rec['agreement'], True)}" if rec.get("agreement")
               else f"**No agreement** ({rec.get('ended_by') or 'ended'})")
        body = "\n\n".join(lines + [end]) if lines else end
        if rec.get("keep") == "offers":
            body += "\n\n*Only the offers were kept, not the messages.*"
        return [ui.card(ui.markdown(body, size="sm"), title=f"{rec['id']} as a chat")]

    def _plot(self, rec: dict, opp: bool) -> list[ui.Component]:
        st = self.information
        own, other = st.human_role, st._other_role(rec)
        offers = [o for o in rec.get("offers") or [] if o.get("offer") is not None]
        if opp:
            return [self._utility_plot(rec, offers, own, other)]
        comps: list[ui.Component] = []
        utilities = st.past_utilities("assistant" if self._viewer() == "assistant" else "human")
        if utilities != "none":
            fig = go.Figure()
            for who, color in (("Your side", HUMAN_COLOR), ("Opponent", AGENT_COLOR)):
                pts = [o for o in offers if self._who(rec, o.get("by")) == who]
                if pts:
                    fig.add_trace(go.Scatter(x=[int(o["step"]) + 1 for o in pts],
                                             y=[100 * float((o.get("utilities") or {}).get(own) or 0) for o in pts],
                                             mode="lines+markers", name=f"{who}'s offers", line=dict(color=color)))
            fig.update_layout(**base_layout(240, xaxis_title="Round", yaxis_title="Worth to your side (%)"))
            comps.append(ui.card(ui.plot(fig), title="Worth of the offers to your side"))
        issues = [str(i.name) for i in self.session.issues]
        issue = self.values.get("issue") if self.values.get("issue") in issues else (issues[0] if issues else None)
        if issue is not None:
            counts: dict[str, dict[str, int]] = {"Your side": {}, "Opponent": {}}
            order: list[str] = []
            for o in offers:
                v = str(((self.session.display_outcome(dict(o["offer"])) or o["offer"]) or {}).get(issue, ""))
                if v not in order:
                    order.append(v)
                d = counts[self._who(rec, o.get("by"))]
                d[v] = d.get(v, 0) + 1
            try:
                order.sort(key=lambda x: float(x))
            except ValueError:
                pass
            fig = go.Figure()
            for who, color in (("Your side", HUMAN_COLOR), ("Opponent", AGENT_COLOR)):
                fig.add_trace(go.Bar(x=order, y=[counts[who].get(v, 0) for v in order], name=who, marker_color=color))
            fig.update_layout(**base_layout(240, xaxis_title=issue, yaxis_title="Times offered"), barmode="group")
            comps += [ui.select("issue", issues, issue, label="Issue"),
                      ui.card(ui.plot(fig), title=f"Options of {issue} offered")]
        return comps

    def _utility_plot(self, rec: dict, offers: list, own: str, other: str) -> ui.Component:
        from hani2.past_negotiations import ufun_from_data

        fig = go.Figure()
        os_ = self.session.scenario.outcome_space if self.session.scenario is not None else None
        uf = rec.get("ufuns") or {}
        a, b = ufun_from_data(uf.get(own), os_), ufun_from_data(uf.get(other), os_)
        if a is not None and b is not None:
            try:
                outs = list(os_.enumerate_or_sample(max_cardinality=3000))
                fig.add_trace(go.Scatter(x=[float(b(o)) for o in outs], y=[float(a(o)) for o in outs], mode="markers",
                                         name="Outcomes", marker=dict(color="rgba(128,128,128,0.4)", size=4),
                                         hoverinfo="skip"))
            except Exception:  # noqa: BLE001
                pass
        for who, color in (("Your side", HUMAN_COLOR), ("Opponent", AGENT_COLOR)):
            pts = [o for o in offers if self._who(rec, o.get("by")) == who]
            if pts:
                fig.add_trace(go.Scatter(x=[(o.get("utilities") or {}).get(other) for o in pts],
                                         y=[(o.get("utilities") or {}).get(own) for o in pts],
                                         mode="lines+markers", name=f"{who}'s offers", line=dict(color=color),
                                         text=[f"round {int(o['step']) + 1}" for o in pts]))
        if rec.get("agreement"):
            u = rec.get("utilities") or {}
            fig.add_trace(go.Scatter(x=[u.get(other)], y=[u.get(own)], mode="markers", name="Agreement",
                                     marker=dict(color="#22c55e", size=14, symbol="star")))
        rv = rec.get("reserved_values") or {}
        fig.update_layout(**base_layout(380, xaxis_title=f"Opponent ({other}) utility",
                                        yaxis_title=f"Your side ({own}) utility"))
        if rv.get(own) is not None:
            fig.add_hline(y=float(rv[own]), line_dash="dot", line_color=HUMAN_COLOR)
        if rv.get(other) is not None:
            fig.add_vline(x=float(rv[other]), line_dash="dot", line_color=AGENT_COLOR)
        return ui.card(ui.plot(fig), title=f"{rec['id']} in utility space",
                       collapsible=False)

    def on_action(self, action: str, payload: dict[str, Any]) -> None:
        if action == "pick":
            row = payload.get("row") or {}
            if row.get("Id"):
                self.values["negotiation"] = row["Id"]
                self.refresh()


def _agent(spec: Any) -> str:
    if not spec:
        return ""
    from hani2.information import _agent_label

    return _agent_label(spec)
