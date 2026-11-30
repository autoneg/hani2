import { useEffect, useState } from "react";
import { History, MessagesSquare, ScatterChart } from "lucide-react";
import { api } from "../../api";
import { Plot } from "../../ui/Plot";
import { Group } from "../Group";
import { InfoRow, Row } from "../Row";
import { Select } from "../controls/Select";
import { Segmented } from "../controls/Segmented";
import { Stepper } from "../controls/Stepper";
import { Tags } from "../controls/Tags";
import { Note, Spinner } from "../schema";
import { toast } from "../toast";
import { shortPath } from "../layer";

const enc = encodeURIComponent;
const pct = (x: any) => (typeof x === "number" ? `${Math.round(x * 100)}%` : "—");
const f2 = (x: any) => (typeof x === "number" ? x.toFixed(2) : "—");
const outcomeText = (o: any) => (o ? Object.entries(o).map(([k, v]) => `${k}: ${v}`).join(", ") : "—");
const agentName = (s: any) => (s === "Assistant" ? "Assistant (autopilot)" : String(s ?? "").split(":").pop()?.split(".").pop() ?? "");

type AgentChoice = { mode: string; agent?: string | null; agents?: string[] };
type Form = {
  count: number;
  self_preferences: string;
  opponent_preferences: string;
  self_reserved: string;
  opponent_reserved: string;
  self_agent: AgentChoice;
  opponent_agent: AgentChoice;
  keep: string;
  n_steps: number;
  noise: number;
  seed: number;
  all_roles: boolean;
  save: boolean;
};

const CHOICE_LABEL: Record<string, string> = { same: "Same", similar: "Similar", any: "Any (unrelated)" };
const AGENT_LABEL: Record<string, string> = { same: "Same agent", variable: "Variable", runtime: "At run time" };

/** The past negotiations of the scenario on screen (``/api/admin/scenarios/past/{token}``): the
 *  conditions they were generated under, a summary table, and one of them as a chat or a 2D plot.
 *  A form generates new ones (saved with the scenario when it is a pool scenario). */
export function PastNegotiations({ token }: { token: string }) {
  const [st, setSt] = useState<any>(null);
  const [pick, setPick] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = () =>
      api<any>(`/api/admin/scenarios/past/${enc(token)}`)
        .then((x) => {
          if (!live) return;
          setSt(x);
          if (x.status === "pending") timer = setTimeout(load, 1500);
        })
        .catch((e) => live && setSt({ error: e.message }));
    load();
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
    };
  }, [token, tick]);
  useEffect(() => setPick(null), [token]);
  if (!st) return <Group><div className="px-4"><Spinner /></div></Group>;
  if (st.error && !st.negotiations) return <Note tone="warn">{st.error}</Note>;
  const negs: any[] = st.negotiations ?? [];
  const chosen = pick ?? negs[0]?.id ?? null;
  return (
    <>
      <Generate st={st} token={token} onStarted={() => setTick((k) => k + 1)} />
      <div className="mt-3" />
      {st.status === "pending" && <Group><div className="flex items-center gap-2 px-4 py-3 text-sm text-muted"><Spinner /> Playing the past negotiations…</div></Group>}
      {st.status === "failed" && <Note tone="warn">Could not generate them: {st.error}</Note>}
      {st.conditions && (
        <Group title="How they were generated" footer={st.file ? `Saved in ${shortPath(st.file)}` : st.source === "generated" ? "Kept in memory only (a generated sample or a bundled template)." : undefined}>
          {Object.entries(st.conditions_text ?? {}).map(([k, v]) => <InfoRow key={k} label={k[0].toUpperCase() + k.slice(1)} value={String(v)} />)}
        </Group>
      )}
      {st.status !== "pending" && !negs.length && <Note>This scenario has no past negotiations. Generate some above.</Note>}
      {negs.length > 0 && (
        <>
          <div className="mt-3" />
          <Group title={`Past negotiations (${negs.length})`} footer="Similarity: how alike a past party's preferences are to this scenario's (1: the same ranking of deals, 0: unrelated). Click a row to see it.">
            <div className="scroll-thin max-h-[420px] overflow-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted">
                    {["Id", "Your side", "Opponent", "Result", "Rounds", "Your side got", "Opponent got", "Your no-deal", "Opponent no-deal", "Your similarity", "Opponent similarity"].map((h) => (
                      <th key={h} className={`px-3 py-2 font-medium ${/got|deal|similarity|Rounds/.test(h) ? "text-right" : ""}`}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {negs.map((n) => (
                    <tr key={n.id} onClick={() => setPick(n.id)} className={`cursor-pointer border-t border-line/70 hover:bg-sunken ${n.id === chosen ? "bg-you/10" : ""}`}>
                      <td className="px-3 py-1.5 font-medium">{n.id}</td>
                      <td className="whitespace-nowrap px-3 py-1.5">{agentName(n.self_agent)} <span className="text-xs text-muted">{n.self_role}</span></td>
                      <td className="whitespace-nowrap px-3 py-1.5">{agentName(n.opponent_agent)} <span className="text-xs text-muted">{n.opponent_role}</span></td>
                      <td className="whitespace-nowrap px-3 py-1.5" title={n.agreement ? outcomeText(n.agreement) : undefined}>{n.agreement ? "Agreement" : <span className="text-muted">No agreement{n.ended_by && n.ended_by !== "agreement" ? ` (${n.ended_by})` : ""}</span>}</td>
                      <td className="tnum px-3 py-1.5 text-right">{n.steps ?? "—"}</td>
                      <td className="tnum px-3 py-1.5 text-right">{pct(n.self_utility)}</td>
                      <td className="tnum px-3 py-1.5 text-right">{pct(n.opponent_utility)}</td>
                      <td className="tnum px-3 py-1.5 text-right">{pct(n.self_reserved)}</td>
                      <td className="tnum px-3 py-1.5 text-right">{pct(n.opponent_reserved)}</td>
                      <td className="tnum px-3 py-1.5 text-right">{f2(n.self_similarity)}</td>
                      <td className="tnum px-3 py-1.5 text-right">{f2(n.opponent_similarity)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Group>
          {chosen && <div className="mt-3"><PastDetail key={`${token}:${chosen}:${tick}`} token={token} pid={chosen} /></div>}
        </>
      )}
    </>
  );
}

function PastDetail({ token, pid }: { token: string; pid: string }) {
  const [d, setD] = useState<any>(null);
  const [view, setView] = useState<"chat" | "plot">("chat");
  useEffect(() => {
    let live = true;
    api<any>(`/api/admin/scenarios/past/${enc(token)}/${enc(pid)}`).then((x) => live && setD(x)).catch((e) => live && setD({ error: e.message }));
    return () => void (live = false);
  }, [token, pid]);
  if (!d) return <Group><div className="px-4"><Spinner /></div></Group>;
  if (d.error) return <Note tone="warn">{d.error}</Note>;
  const s = d.summary;
  return (
    <Group
      title={<span className="inline-flex items-center gap-1.5"><History size={13} /> {pid}: {s.agreement ? `agreement after ${s.steps} rounds` : "no agreement"}</span>}
      actions={<Segmented value={view} onChange={setView} options={[["chat", "Chat"], ["plot", "2D plot"]]} label="Show as" />}
      footer={d.keep === "offers" ? "Only the offers were kept, not the messages." : undefined}
    >
      {view === "chat" ? (
        <div className="scroll-thin max-h-[520px] space-y-2 overflow-auto px-4 py-3">
          {d.messages.map((m: any, k: number) => {
            const mine = m.side === "self";
            return (
              <div key={k} className={`flex ${mine ? "justify-end" : "justify-start"}`}>
                <div className={`max-w-[80%] rounded-xl px-3 py-2 text-sm ${mine ? "bg-you/10" : "bg-sunken"}`}>
                  <div className="mb-0.5 flex items-center gap-2 text-[0.7rem] text-muted">
                    <MessagesSquare size={11} /> Round {m.round} · {mine ? "your side" : "opponent"} ({m.by})
                  </div>
                  {m.offer && <div className="font-medium">{outcomeText(m.offer)}</div>}
                  {m.text && <div className="mt-0.5 whitespace-pre-wrap">{m.text}</div>}
                  {m.offer && <div className="tnum mt-0.5 text-[0.7rem] text-muted">your side {pct(m.self_utility)} · opponent {pct(m.opponent_utility)}</div>}
                </div>
              </div>
            );
          })}
          <div className="pt-1 text-center text-xs text-muted">{s.agreement ? `Agreement: ${outcomeText(s.agreement)} (your side ${pct(s.self_utility)}, opponent ${pct(s.opponent_utility)})` : `No agreement${s.ended_by ? ` (${s.ended_by})` : ""}`}</div>
        </div>
      ) : (
        <div className="px-2 pb-2">
          <div className="flex items-center gap-1.5 px-2 pt-2 text-xs text-muted"><ScatterChart size={12} /> Each side's offers by the past parties' own preferences; dotted lines are their values on disagreement.</div>
          <Plot figure={d.figure} height={460} />
        </div>
      )}
    </Group>
  );
}

function Generate({ st, token, onStarted }: { st: any; token: string; onStarted: () => void }) {
  const c = st.conditions ?? {};
  const [f, setF] = useState<Form>(() => ({
    count: st.default_count ?? 10,
    self_preferences: c.self_preferences ?? "similar",
    opponent_preferences: c.opponent_preferences ?? "similar",
    self_reserved: c.self_reserved ?? "similar",
    opponent_reserved: c.opponent_reserved ?? "similar",
    self_agent: c.self_agent ?? { mode: "variable", agents: [] },
    opponent_agent: c.opponent_agent ?? { mode: "variable", agents: [] },
    keep: c.keep ?? "full",
    n_steps: c.n_steps ?? 20,
    noise: c.noise ?? 0.25,
    seed: typeof c.seed === "number" ? c.seed : 0,
    all_roles: false,
    save: true,
  }));
  const [busy, setBusy] = useState(false);
  const put = (k: keyof Form, v: any) => setF((x) => ({ ...x, [k]: v }));
  const choices = (st.choices ?? ["same", "similar", "any"]).map((v: string) => ({ value: v, label: CHOICE_LABEL[v] ?? v }));
  const go = async () => {
    if (st.file && f.save && !window.confirm(`Replace ${shortPath(st.file)}? Its records (and any edits made by hand) are lost.`)) return;
    setBusy(true);
    try {
      await api(`/api/admin/scenarios/past/${enc(token)}`, {
        method: "POST",
        body: { ...f, roles: f.all_roles ? st.roles : [st.participant_role] },
      });
      onStarted();
    } catch (e: any) {
      toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };
  const agentRow = (side: "self_agent" | "opponent_agent", label: string, runtimeHint: string) => {
    const a = f[side];
    return (
      <Row label={label} hint={a.mode === "runtime" ? runtimeHint : a.mode === "same" ? "One agent for every record (the one named, else one chosen at random from the list)" : "Each record picks one from the list (empty: the standard negotiators)"} wide>
        <div className="flex flex-wrap items-center gap-2">
          <Select label={label} value={a.mode} onChange={(v) => put(side, { ...a, mode: v })} options={(st.agent_modes ?? ["same", "variable", "runtime"]).map((v: string) => ({ value: v, label: AGENT_LABEL[v] ?? v }))} />
          {a.mode === "same" && <Select label={`${label}: agent`} value={a.agent ?? ""} onChange={(v) => put(side, { ...a, agent: v || null })} options={[{ value: "", label: "Chosen at random" }, ...(st.agents ?? [])]} />}
          {a.mode !== "runtime" && <Tags label={`${label}: from`} value={a.agents} onChange={(v) => put(side, { ...a, agents: v })} placeholder="Any standard negotiator" suggestions={st.agents} />}
        </div>
      </Row>
    );
  };
  return (
    <Group
      title="Generate past negotiations"
      footer={st.can_save ? "They replace this scenario's _past_negotiations.yaml (with the conditions above them)." : "This is a generated sample or a bundled template: the past negotiations stay on this page only."}
      actions={<button className="btn-primary" onClick={go} disabled={busy || st.status === "pending"}>{busy || st.status === "pending" ? "Generating…" : "Generate"}</button>}
    >
      <Row label="How many" hint="Past negotiations per role (default 10)"><Stepper label="How many" value={f.count} min={1} max={500} onChange={(v) => put("count", v ?? 10)} /></Row>
      <Row label="Your side's preferences" hint="The party in the participant's role, against this scenario's"><Select label="Your side's preferences" value={f.self_preferences} onChange={(v) => put("self_preferences", v)} options={choices} /></Row>
      <Row label="Opponent's preferences"><Select label="Opponent's preferences" value={f.opponent_preferences} onChange={(v) => put("opponent_preferences", v)} options={choices} /></Row>
      <Row label="Your side's value on disagreement"><Select label="Your side's value on disagreement" value={f.self_reserved} onChange={(v) => put("self_reserved", v)} options={choices} /></Row>
      <Row label="Opponent's value on disagreement"><Select label="Opponent's value on disagreement" value={f.opponent_reserved} onChange={(v) => put("opponent_reserved", v)} options={choices} /></Row>
      {agentRow("self_agent", "Your side's agent", "At run time: the participant's Assistant on autopilot (or its autopilot negotiator); generated here, it varies")}
      {agentRow("opponent_agent", "Opponent's agent", "At run time: the opponent the participant faces; generated here, it varies")}
      <Row label="Keep" hint="Every message with its text, or only the offers">
        <Select label="Keep" value={f.keep} onChange={(v) => put("keep", v)} options={[{ value: "full", label: "The whole negotiation (with text)" }, { value: "offers", label: "Only the offers" }]} />
      </Row>
      <Row label="Rounds" hint="Of each past negotiation"><Stepper label="Rounds" value={f.n_steps} min={2} max={500} onChange={(v) => put("n_steps", v ?? 20)} /></Row>
      <Row label="How different is similar" hint="0: the same, 1: very different"><Stepper label="Noise" value={f.noise} min={0} max={1} step={0.05} onChange={(v) => put("noise", v ?? 0.25)} /></Row>
      <Row label="Seed"><Stepper label="Seed" value={f.seed} min={0} onChange={(v) => put("seed", v ?? 0)} /></Row>
      <Row label="For every role" hint={`Off: your side is the participant's role (${st.participant_role}); on: records for each role, so the file serves whichever the participant plays`}>
        <Select label="For every role" value={f.all_roles ? "yes" : "no"} onChange={(v) => put("all_roles", v === "yes")} options={[{ value: "no", label: "No" }, { value: "yes", label: "Yes" }]} />
      </Row>
      {st.can_save && (
        <Row label="Save with the scenario">
          <Select label="Save with the scenario" value={f.save ? "yes" : "no"} onChange={(v) => put("save", v === "yes")} options={[{ value: "yes", label: "Yes" }, { value: "no", label: "No, only on this page" }]} />
        </Row>
      )}
    </Group>
  );
}
