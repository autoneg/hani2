import { RawFile } from "../RawFile";
import { useEffect, useState } from "react";
import { BookOpen, FlaskConical, FolderKanban, Info, Plus, Save, X } from "lucide-react";
import { api } from "../../api";
import { Markdown } from "../../ui/Markdown";
import { Group } from "../Group";
import { InfoRow, Row, Tile } from "../Row";
import { Disclosure } from "../Disclosure";
import { useNav } from "../Nav";
import { shortPath, useLayer } from "../layer";
import { BASE } from "../../router";
import { CopyField } from "../CopyField";
import { Select } from "../controls/Select";
import { Stepper } from "../controls/Stepper";
import { TextArea, TextField } from "../controls/TextField";
import { Tags } from "../controls/Tags";
import { Checks } from "../controls/Checks";
import { Note, Spinner } from "../schema";
import { toast } from "../toast";
import { useScheduling as useSchedulingMethods } from "../help";
import { type LiveMode, HAN_SETS, MODE_LABEL, assignOptions, crossingActive, hanEntry, hanToken, hanYearLabel, hanYears, items, kOfN, liveMode, modeProblems, pairingDefaults, schedulingUse } from "../modes";
import { ScoresGroup } from "../ScoreBuilder";
import { LeaderboardSettings } from "../LeaderboardSettings";

const PROJECT_FIELDS = ["name", "full_name", "short_description", "link", "year", "kind", "organizer", "contact"];
const STUDY_FIELDS = ["name", "project", "type", "title", "link", "year", "start", "end", "prolific_study_id", "completion_code", "completion_url", "end_text", "organizer", "contact"];
const INFO_KEYS = ["path", "legacy", "participants", "results_rows", "default", "links", "yaml", "studies", "scheduling_effective", "study_mode_effective", "editor", "errors"];
const KINDS = [
  { value: "none", label: "Research (none)" },
  { value: "opponent", label: "Opponents are evaluated" },
  { value: "assistant", label: "Assistants are evaluated" },
];
const TYPES = [
  { value: "prolific", label: "Prolific" },
  { value: "online", label: "Online (link)" },
  { value: "lab", label: "Lab (in person)" },
];
const LINK_LABELS: Record<string, [string, string]> = {
  prolific: ["Prolific study URL", "Paste into Prolific's study URL; Prolific fills the placeholders"],
  participant: ["Participant link", "Replace <PARTICIPANT_ID> with each participant's id"],
  session_code: ["Lab session link", "Replace <SESSION_CODE> with the code you hand out"],
  play: ["Play link", "Opens the study without an account"],
  app: ["App link", "Participants with accounts log in here"],
};

/** Split a GET payload into the editable data (round-tripping unknown keys, which are text variables). */
function dataOf(d: any, fields: string[]) {
  const out: any = {};
  for (const [k, v] of Object.entries(d)) if (!INFO_KEYS.includes(k) && k !== "name" && k !== "project") out[k] = v;
  for (const f of fields) if (out[f] === "" || out[f] == null) delete out[f];
  return out;
}
/** ``obj`` with ``k`` set (``null`` / empty: removed). */
function putKey(obj: any, k: string, v: any) {
  const n = { ...(obj ?? {}) };
  if (v === null || v === undefined) delete n[k];
  else n[k] = v;
  return n;
}
/** The unsaved ``data`` with the file's fresh ``scores`` (after a score endpoint wrote the file), so a
 *  later page Save keeps what the endpoint wrote; every other unsaved edit stays. */
function withScores(data: any, nested: "defaults" | "overrides", fresh: any) {
  const inner = putKey(data?.[nested], "scores", fresh?.[nested]?.scores);
  return { ...data, [nested]: inner };
}
const extraKeys = (data: any, fields: string[], nested: string) => Object.keys(data).filter((k) => !fields.includes(k) && k !== nested && k !== "scheduling");

export const PROJECT_ENTRIES = [
  { id: "projects-list", label: "Projects", hint: "Every project and its studies; open a study for its participant links (Prolific URL, play, online and lab links) and Assistant balance", keywords: "participant links copy url prolific" },
  { id: "project-new", label: "New project", hint: "Create a project (project.yaml)" },
];

export function Projects() {
  const [d, setD] = useState<any>(null);
  const [name, setName] = useState("");
  const nav = useNav();
  const { reload } = useLayer();
  const load = () => api("/api/admin/projects").then(setD).catch((e) => toast(e.message, "error"));
  useEffect(() => {
    load();
  }, []);
  if (!d) return <Spinner />;
  const create = async () => {
    try {
      await api(`/api/admin/projects/${encodeURIComponent(name)}`, { method: "PUT", body: { data: { kind: "none" } } });
      toast(`Created project ${name}`);
      setName("");
      await load();
      reload();
      nav.push({ title: name, render: () => <ProjectView name={name} /> });
    } catch (e: any) {
      toast(e.message, "error");
    }
  };
  return (
    <>
      <Group title="Projects" footer={d.default_study ? `Plain URLs (without /s/<project>/<study>) use the default study ${d.default_study}.` : "Plain URLs (without /s/<project>/<study>) use no study."} id="setting-projects-list">
        {d.projects.map((p: any) => (
          <Disclosure
            key={p.name}
            icon={<Tile icon={FolderKanban} color={p.name === "default" ? "bg-muted" : "bg-you"} />}
            label={p.full_name ? `${p.name} — ${p.full_name}` : p.name}
            hint={[p.kind !== "none" && KINDS.find((k) => k.value === p.kind)?.label, p.year, p.short_description].filter(Boolean).join(" · ") || (p.name === "default" ? "The default project (its settings are the settings folder)" : undefined)}
            value={`${p.studies.length} ${p.studies.length === 1 ? "study" : "studies"}`}
            title={p.name}
            render={() => <ProjectView name={p.name} />}
          />
        ))}
      </Group>
      <Group title="New project" footer="Letters, digits, '.', '_' and '-'." id="setting-project-new">
        <Row label="Project name" hint="Short name used in URLs, e.g. HI2027">
          <TextField label="New project name" value={name} onChange={setName} className="w-44" placeholder="HI2027" />
          <button className="btn-primary" disabled={!name} onClick={create}>
            <Plus size={15} /> Create
          </button>
        </Row>
      </Group>
    </>
  );
}

/* ---------- shared editors ---------- */
/** ``GET /api/admin/scheduling-methods``: the methods of each dimension and the defaults (fetched once). */
const useScheduling = () => useSchedulingMethods((e) => toast(e.message, "error"));

/** How many Assistants a layer's pool has after the groups are expanded (``null``: unknown). */
function usePoolSize(layer: string | undefined, version: unknown) {
  const [n, setN] = useState<number | null>(null);
  useEffect(() => {
    if (!layer) return;
    api(`/api/admin/pools/assistant?layer=${encodeURIComponent(layer)}`).then((r: any) => setN(Array.isArray(r?.effective) ? r.effective.length : null)).catch(() => setN(null));
  }, [layer, version]);
  return n;
}

/** How each dimension is scheduled: this file's choice, else ``inherit`` (``effective``: what the study uses). */
function SchedulingGroup({ value, onChange, inherit, effective, k, layer, version, inherited, live }: { value: any; onChange: (v: any) => void; inherit: string; effective?: Record<string, string>; k?: number | null; layer?: string; version?: unknown; inherited?: Record<string, any>; live?: LiveMode }) {
  const m = useScheduling();
  const n = usePoolSize(layer, version);
  if (!m) return m === null ? null : <Spinner />;
  const v = value ?? {};
  const dims: [string, string, string][] = [["opponents", "Opponents", "scheduling.opponents"], ["assistants", "Assistants", "scheduling.assistants"], ["scenarios", "Scenarios", "scheduling.scenarios"]];
  const method = (dim: string) => v[dim] ?? effective?.[dim] ?? m.defaults?.[dim];
  const setOpt = (key: string, x: any) => {
    const nv = { ...v };
    if (x === null || x === undefined || x === "") delete nv[key];
    else nv[key] = x;
    onChange(nv);
  };
  // the options are merged like the dimensions: this file's value, else the project's, else the default
  const repeats: boolean | null = v.assistant_repeats ?? inherited?.assistant_repeats ?? null;
  const cross: string = v.cross ?? inherited?.cross ?? m.options?.cross?.default ?? "shift";
  const kn = kOfN(method("assistants"), k, n, repeats);
  const crossOn = crossingActive(method("assistants"), method("opponents"), cross);
  const inhRepeats = inherited?.assistant_repeats;
  const inhCross = inherited?.cross ?? m.options?.cross?.default;
  // what the mode as edited now uses (§4.2: in Paired the opponent is the other person)
  const use = schedulingUse(live?.mode, live?.kind ?? "none");
  const unused: Record<string, string> = { opponents: use.opponents, assistants: use.assistants };
  const modeHint: Record<string, string> = { assistants: use.assistantsHint, scenarios: use.scenariosHint };
  return (
    <Group title="Scheduling" footer={`How HANI2 assigns each human. “${inherit}” keeps the value from the ${inherit === "Default" ? "server default" : "project"}.`} id="setting-scheduling">
      {dims.map(([k, l, help]) => {
        const opts = m.dimensions?.[k] ?? [];
        const cur = opts.find((o: any) => o.key === v[k]);
        // what an unset dimension uses (the study's effective value is its own once it sets one)
        const inh = v[k] ? undefined : opts.find((o: any) => o.key === (effective?.[k] ?? m.defaults?.[k]));
        // a dimension the mode does not use: a note, and the selector only while this file sets a value
        if (unused[k] && !v[k])
          return <InfoRow key={k} id={`scheduling-${k}`} help={help} label={l} value="not used" hint={unused[k]} />;
        const hint = unused[k] ? `${unused[k]}; this file's value is ignored (reset it)` : [modeHint[k], cur ? cur.summary : inh?.summary].filter(Boolean).join(". ");
        return (
          <Row key={k} id={`scheduling-${k}`} help={help} label={l} hint={hint} overridden={!!v[k]} onReset={() => { const n = { ...v }; delete n[k]; onChange(n); }}>
            <Select
              label={`${l} scheduling`}
              value={v[k] ?? ""}
              onChange={(x) => {
                const n = { ...v };
                if (x) n[k] = x;
                else delete n[k];
                onChange(n);
              }}
              options={[{ value: "", label: `${inherit}${inh ? ` (${inh.title})` : ""}` }, ...opts.map((o: any) => ({ value: o.key, label: o.title }))]}
            />
          </Row>
        );
      })}
      <Row id="assignment-k-of-n" help="assignment.k_of_n" label="K of N" hint={kn.perNegotiation ? "Counted negotiations against the Assistants in the pool" : "Counted negotiations and the Assistants in the pool"}>
        <span className={`text-right text-sm ${kn.warn ? "font-medium text-warn" : "text-muted"}`} data-k-of-n={kn.warn ? "warn" : "ok"}>{kn.text}</span>
      </Row>
      <Row id="scheduling-assistant-repeats" help="scheduling.assistant_repeats" label="Repeats" hint="assistant_repeats: may a person get the same Assistant twice?" overridden={v.assistant_repeats !== undefined} onReset={() => setOpt("assistant_repeats", null)}>
        <Select
          label="Repeats"
          value={v.assistant_repeats === undefined ? "" : v.assistant_repeats ? "yes" : "no"}
          onChange={(x) => setOpt("assistant_repeats", x === "" ? null : x === "yes")}
          options={[{ value: "", label: `${inherit} (${inhRepeats === undefined ? "unset" : inhRepeats ? "yes" : "no"})` }, { value: "yes", label: "Yes: wrap around" }, { value: "no", label: "No: at most once" }]}
        />
      </Row>
      {use.cross && v.cross === undefined ? <InfoRow id="scheduling-cross" help="scheduling.cross" label="Crossing" value="not used" hint={use.cross} /> : <Row id="scheduling-cross" help="scheduling.cross" label="Crossing" hint={crossOn ? "Active: the opponents are shifted against the Assistants" : cross === "shift" ? "Applies only when the Assistants change every negotiation and the opponents use latin_square or cyclic" : "Off: the Assistant and the opponent may be confounded"} overridden={v.cross !== undefined} onReset={() => setOpt("cross", null)}>
        <Select label="Crossing" value={v.cross ?? ""} onChange={(x) => setOpt("cross", x || null)} options={[{ value: "", label: `${inherit} (${inhCross})` }, { value: "shift", label: "shift" }, { value: "none", label: "none" }]} />
      </Row>}
      <Disclosure id="scheduling-about" icon={<Info size={16} className="text-you" />} label="About these methods" hint="What each method does, with examples, advantages and disadvantages" title="Scheduling methods" render={() => <SchedulingAbout m={m} />} />
    </Group>
  );
}

function SchedulingAbout({ m }: { m: any }) {
  return (
    <>
      {Object.entries(m.dimensions ?? {}).map(([dim, opts]: any) => (
        <section key={dim} className="mb-8">
          <h2 className="mb-3 text-lg font-semibold capitalize">{dim}</h2>
          {opts.map((o: any) => (
            <Group key={o.key} title={<>{o.title} {m.defaults?.[dim] === o.key && <span className="ml-1 rounded bg-you/10 px-1.5 text-[0.68rem] text-you">default</span>}</>}>
              <div className="px-4 py-3">
                <p className="mb-2 text-sm text-muted">{o.summary}</p>
                <Markdown math text={o.details ?? ""} />
              </div>
            </Group>
          ))}
        </section>
      ))}
    </>
  );
}

/** The defaults a project gives its studies (``defaults``) or a study's overrides (``overrides``). Empty = inherit. */
function DefaultsGroup({ title, value, onChange, meta, inherit, footer, ed, effective, kind }: { title: string; value: any; onChange: (v: any) => void; meta: any; inherit: string; footer?: string; ed?: any; effective?: any; kind?: string }) {
  const v = value ?? {};
  const inh = ed?.inherited ?? {};
  const live = liveMode(v, ed, kind);
  const { declared, derived, mode, opponents } = live;
  const problems = modeProblems(declared, opponents, live.assistants, live.kind);
  const put = (k: string, x: any) => {
    const n = { ...v };
    if (x === null || x === undefined || x === "" || (Array.isArray(x) && !x.length)) delete n[k];
    else n[k] = x;
    onChange(n);
  };
  const tri = (k: string) => (
    <Select label={k} value={v[k] === undefined ? "" : v[k] ? "yes" : "no"} onChange={(x) => put(k, x === "" ? null : x === "yes")} options={[{ value: "", label: inherit }, { value: "yes", label: "Yes" }, { value: "no", label: "No" }]} />
  );
  const num = (k: string, step = 1) => <Stepper label={k} value={v[k] ?? null} nullable placeholder={inherit.toLowerCase()} step={step} min={0} onChange={(x) => put(k, x)} />;
  const sets = Object.keys(meta?.scenario_sets ?? {});
  return (
    <>
    <Group title={title} footer={footer ?? `Empty fields keep the ${inherit.toLowerCase()} value.`}>
      <Row id="study-mode" help="study_mode" label="Mode" overridden={!!v.study_mode} onReset={() => put("study_mode", null)}>
        <Select
          label="Mode"
          value={v.study_mode ?? ""}
          onChange={(x) => put("study_mode", x || null)}
          options={[
            { value: "", label: inh.study_mode ? `${inherit} (${MODE_LABEL[inh.study_mode as keyof typeof MODE_LABEL] ?? inh.study_mode})` : `Derived from the opponents (${MODE_LABEL[derived]})` },
            { value: "solo", label: "Solo" },
            { value: "paired", label: "Paired" },
            { value: "mixed", label: "Mixed" },
          ]}
        />
      </Row>
      {problems.length > 0 && (
        <div className="px-4 py-2 text-sm text-bad" role="alert" data-mode-problem>
          {problems.map((p) => <div key={p}>{p}. Saving is refused until the mode and the opponents agree.</div>)}
        </div>
      )}
      {!problems.length && effective?.mode_error && !v.study_mode && !v.opponents && (
        <div className="px-4 py-2 text-sm text-bad" role="alert">{(effective.errors ?? []).join(" · ")}</div>
      )}
      {live.fromEnv && <div className="px-4 py-2 text-xs text-muted" data-env-pool>No file names the opponents: the pool {`[${items(opponents).join(", ")}]`} comes from env.json, and the mode is checked against it.</div>}
      {live.kind === "opponent" && mode === "paired" && <div className="px-4 py-2 text-sm text-warn" data-han-paired>Paired in a HAN project tests no HAN agent; its results are not ranked.</div>}
      {mode !== "paired" && <HanAgents own={v.opponents} inherited={inh.opponents} onChange={(x) => put("opponents", x)} ed={ed} />}
      <Row label="Scenario set" help="scenario_set" hint="The scenario types and their order">
        <Select label="Scenario set" value={v.scenario_set ?? ""} onChange={(x) => put("scenario_set", x)} options={[{ value: "", label: inherit }, ...sets]} />
      </Row>
      <Row label="Strict scenarios" help="strict_scenarios" hint="strict_scenarios: serve saved scenarios only; a missing or broken pool is an error, never a generated scenario">{tri("strict_scenarios")}</Row>
      <Row label="Simple scenarios" help="simple_scenarios" hint="simple_scenarios: generate scenarios with round numbers and linear or symmetric preferences, and serve only saved scenarios generated that way">{tri("simple_scenarios")}</Row>
      <Row label="Normalized scenarios" help="normalized_scenarios" hint="normalized_scenarios: generate scenarios normalized as negmas does it, every deal worth 0 to 1 and weights adding up to 1 (the default); off, they are kept as their generators draw them (only Grocery draws such ones; simple scenarios stay normalized). Saved scenarios are served as saved">{tri("normalized_scenarios")}</Row>
      <Row label="Assume normalized" help="assume_normalized" hint="assume_normalized: start every negotiation on the scenario as it is, without checking that it is normalized (off: a scenario that is not normalized is normalized when the negotiation starts; a normalized one is used as it is)">{tri("assume_normalized")}</Row>
      <Row label="Forced value on disagreement" help="force_reserved_value" hint="force_reserved_value: the participant's value on disagreement (0 to 1 on normalised scenarios) in every negotiation, whatever the scenario says; the opponent keeps the scenario's. Empty: each scenario's own values">
        <Stepper label="Forced value on disagreement" value={v.force_reserved_value ?? null} nullable placeholder={inherit.toLowerCase()} step={0.05} min={0} onChange={(x) => put("force_reserved_value", x)} />
      </Row>
      <Row label="Counted negotiations" help="n_required" hint="n_required: K, the counted negotiations per participant">{num("n_required")}</Row>
      <Row label="Practice round" help="practice" hint="A first negotiation that does not count">{tri("practice")}</Row>
      <Row label="Practice time limit (s)">{num("practice_time_limit", 30)}</Row>
      <Row label="Counted time limit (s)">{num("counted_time_limit", 30)}</Row>
      <Row label="Time limit (s)" hint="Per negotiation, outside Prolific studies">{num("time_limit", 30)}</Row>
      <Row label="Rounds" hint="n_steps">{num("n_steps", 10)}</Row>
      <Row label="Expected minutes" hint="minutes, shown in texts as {{minutes}}">{num("minutes", 5)}</Row>
      <Row id="assistant-type" label="Assistant type" help="assistant_type" overridden={!!v.assistant_type} onReset={() => put("assistant_type", null)} hint="assistant_type: Copilot, the full Assistant (it can act in the negotiation, shape the screen and use tools), or Advisor, an Assistant that only talks, on a fixed screen with the scenario information beside its chat. A study runs only Assistants of its type. HANI2_ASSISTANT_TYPE wins when set">
        <Select label="assistant_type" value={v.assistant_type ?? ""} onChange={(x) => put("assistant_type", x || null)} options={[{ value: "", label: inh.assistant_type ? `${inherit} (${inh.assistant_type === "advisor" ? "Advisor" : "Copilot"})` : `${inherit} (Copilot)` }, { value: "copilot", label: "Copilot: the full Assistant" }, { value: "advisor", label: "Advisor: only talks" }]} />
      </Row>
      <Row label="Assistant starts on" help="assistant_starts_on" hint="assistant_starts_on: Prolific and online participants start with their Assistant switched on (No: off until they switch it on). PROLIFIC_ASSISTANT_ON wins when set">{tri("assistant_starts_on")}</Row>
      <Row label="Questionnaires" help="questionnaires" hint="questionnaires: No switches every questionnaire of the study off (pre, per-negotiation and post-session), whatever the forms say">{tri("questionnaires")}</Row>
      <Row label="Questionnaires ask about" help="questionnaire_agent" hint="questionnaire_agent: the party that {{agent}} names in questionnaires tagged for both the Assistant and the opponent">
        <Select label="Questionnaires ask about" value={v.questionnaire_agent ?? ""} onChange={(x) => put("questionnaire_agent", x || null)} options={[{ value: "", label: inh.questionnaire_agent ? `${inherit} (${inh.questionnaire_agent})` : `From the kind (${(kind ?? live.kind) === "opponent" ? "the opponent" : "the Assistant"})` }, { value: "assistant", label: "The Assistant" }, { value: "opponent", label: "The opponent" }]} />
      </Row>
      <Row label="Participant's role" help="role_rule" hint="role_rule">
        <Select label="Participant's role" value={v.role_rule ?? ""} onChange={(x) => put("role_rule", x)} options={[{ value: "", label: inherit }, ...Object.keys(meta?.role_rules ?? { auto: 1, index: 1, roles: 1, alternate: 1, random: 1 })]} />
      </Row>
      <Row label="Preferred roles" help="human_roles" hint="human_roles, for the roles rule">
        <Tags label="Preferred roles" value={v.human_roles} onChange={(x) => put("human_roles", x)} placeholder="Buyer" />
      </Row>
      <InfoRow label="Opponents and Assistants" value={[v.opponents && `opponents: ${[].concat(v.opponents).join(", ")}`, v.assistants && `assistants: ${[].concat(v.assistants).join(", ")}`].filter(Boolean).join(" · ") || inherit} hint="Choose the pools in Opponents and Assistants (pick this layer there)" />
      <InformationRows value={v.information} onChange={(x) => put("information", x)} inherit={inherit} />
    </Group>
    {(mode === "paired" || mode === "mixed") && <PairingGroup value={v.pairing} onChange={(x) => put("pairing", x)} inherit={inherit} inherited={inh.pairing} mode={mode} declared={!!declared} />}
    </>
  );
}

/** The ``:han<year>-<set>`` entries of this layer's opponent pool: a year (labelled "this year" /
 *  "last year" from the project's year; years no source covers are greyed out) and a set. */
function HanAgents({ own, inherited, onChange, ed }: { own: any; inherited: any; onChange: (v: string[] | null) => void; ed?: any }) {
  const years = hanYears(ed?.project_year, ed?.han?.package_years ?? [], ed?.han?.current_year);
  const first = years.find((y) => y.covered)?.year ?? years[0]?.year;
  const [year, setYear] = useState<number | undefined>(first);
  const [set, setSet] = useState<string>("finalists");
  const pool = own !== undefined ? items(own) : items(inherited);
  const han = pool.filter((x) => hanToken(x));
  const y = years.find((x) => x.year === year);
  const entry = year ? hanEntry(year, set) : "";
  const add = () => onChange([...pool, entry]);
  const remove = (t: string) => {
    const rest = pool.filter((x) => x !== t);
    onChange(rest.length ? rest : null);
  };
  return (
    <Row id="opponents-han" help="opponents.han" label="HAN agents" hint={own === undefined && pool.length ? "Adding writes this layer's own opponent pool, starting from the inherited one" : y && !y.covered ? `No agents for ${y.year}: neither han-agents nor the current year's submissions cover it` : undefined}>
      <span className="flex flex-wrap items-center justify-end gap-1.5">
        {han.map((t) => (
          <span key={t} className="chip py-0.5 text-[0.78rem]">
            {t}
            {own !== undefined && (
              <button aria-label={`Remove ${t}`} className="text-muted hover:text-bad" onClick={() => remove(t)}>
                <X size={12} />
              </button>
            )}
          </span>
        ))}
        {years.length > 0 ? (
          <>
            <select aria-label="HAN year" className="rounded-md border border-line bg-surface py-1 pl-2.5 pr-2 text-sm text-ink focus:border-you focus:outline-none" value={year ?? ""} onChange={(e) => setYear(Number(e.target.value))}>
              {years.map((x) => (
                <option key={x.year} value={x.year} disabled={!x.covered}>{hanYearLabel(x)}</option>
              ))}
            </select>
            <Select label="HAN set" value={set} onChange={setSet} options={HAN_SETS.map((x) => ({ value: x, label: x }))} />
            <button className="btn-secondary text-xs" disabled={!y?.covered || pool.includes(entry)} onClick={add} title={entry}>
              <Plus size={13} /> Add {entry}
            </button>
          </>
        ) : (
          <span className="text-xs text-muted">No HAN agents: install han-agents or set han.current_year</span>
        )}
      </span>
    </Row>
  );
}

/** The ``pairing`` block (Paired and Mixed studies): merged key by key with the layer above. */
function PairingGroup({ value, onChange, inherit, inherited, mode, declared }: { value: any; onChange: (v: any) => void; inherit: string; inherited?: Record<string, any>; mode: string; declared: boolean }) {
  const v = value ?? {};
  // what an empty field uses: the project's block, else the defaults of the mode as edited now
  const effective: Record<string, any> = { ...pairingDefaults(mode, declared), ...(inherited ?? {}) };
  const put = (k: string, x: any) => {
    const n = { ...v };
    if (x === null || x === undefined || x === "" || (Array.isArray(x) && !x.length)) delete n[k];
    else n[k] = x;
    onChange(Object.keys(n).length ? n : null);
  };
  const shown = (k: string) => {
    const e = effective?.[k];
    return e === undefined || e === null ? inherit : `${inherit} (${typeof e === "boolean" ? (e ? "yes" : "no") : Array.isArray(e) ? e.join(", ") : e})`;
  };
  const sel = (k: string, label: string, opts: string[]) => (
    <Select label={label} value={v[k] ?? ""} onChange={(x) => put(k, x)} options={[{ value: "", label: shown(k) }, ...opts]} />
  );
  return (
    <Group title="Pairing" id="setting-pairing" footer="Read only in Paired and Mixed studies. Empty fields keep the value above (the project's block, else the mode's default); a study's block is merged key by key with its project's.">
      <Row id="pairing-scope" help="pairing.scope" label="Where people meet" overridden={v.scope !== undefined} onReset={() => put("scope", null)}>{sel("scope", "Where people meet", ["study", "project", "code"])}</Row>
      <Row id="pairing-assign" help="pairing.assign" label="How a match is formed" hint={mode === "paired" ? "Paired: cells balances who meets whom (the default of a declared Paired study)" : "Mixed: random, as in the game, unless you choose cells or order"} overridden={v.assign !== undefined} onReset={() => put("assign", null)}>
        <Select label="How a match is formed" value={v.assign ?? ""} onChange={(x) => put("assign", x)} options={[{ value: "", label: shown("assign") }, ...assignOptions(mode)]} />
      </Row>
      <Row id="pairing-slack" help="pairing.slack" label="Slack" overridden={v.slack !== undefined} onReset={() => put("slack", null)}>
        <Stepper label="Slack" value={v.slack ?? null} nullable placeholder={String(effective?.slack ?? "")} min={0} step={1} onChange={(x) => put("slack", x)} />
      </Row>
      <Row id="pairing-cell-scenario" help="pairing.cell_scenario" label="Scenario in a cell" overridden={v.cell_scenario !== undefined} onReset={() => put("cell_scenario", null)}>{sel("cell_scenario", "Scenario in a cell", ["type", "name"])}</Row>
      <Row id="pairing-same" help="pairing.allow_same_assistant" label="Same-Assistant matches" overridden={v.allow_same_assistant !== undefined} onReset={() => put("allow_same_assistant", null)}>
        <Select label="Same-Assistant matches" value={v.allow_same_assistant === undefined ? "" : v.allow_same_assistant ? "yes" : "no"} onChange={(x) => put("allow_same_assistant", x === "" ? null : x === "yes")} options={[{ value: "", label: shown("allow_same_assistant") }, { value: "yes", label: "Allowed" }, { value: "no", label: "Not allowed" }]} />
      </Row>
      <Row id="pairing-fallback" help="pairing.fallback" label="When nobody fits" overridden={v.fallback !== undefined} onReset={() => put("fallback", null)}>{sel("fallback", "When nobody fits", ["ai", "wait", "end"])}</Row>
      <Row id="pairing-fallback-opponents" help="pairing.fallback_opponents" label="Fallback opponents" overridden={v.fallback_opponents !== undefined} onReset={() => put("fallback_opponents", null)}>
        <Tags label="Fallback opponents" value={v.fallback_opponents} onChange={(x) => put("fallback_opponents", x)} placeholder=":pan" />
      </Row>
    </Group>
  );
}

/** ``scores_enabled``: this layer's list, or the default (every score; a study: the project's). */
function ScoresEnabledGroup({ value, onChange, project, study, inherit, version }: { value: string[] | undefined; onChange: (v: string[] | null) => void; project: string; study?: string; inherit: string; version: unknown }) {
  const [d, setD] = useState<any>(null);
  useEffect(() => {
    api(`/api/admin/scores?${study ? `study=${encodeURIComponent(`${project}/${study}`)}` : `project=${encodeURIComponent(project)}`}`).then(setD).catch(() => setD(null));
  }, [project, study, version]);
  const all: string[] = (d?.scores ?? []).map((s: any) => s.key);
  const own = Array.isArray(value);
  const shown: string[] = d?.enabled ?? [];
  return (
    <Group title="Scores enabled" id="setting-scores-enabled" footer="Saved with the page. The boards, results views and exports of this layer compute and show the enabled scores.">
      <Row id="scores-enabled" help="scores_enabled" label="Enabled scores" hint={own ? `${value!.length} chosen here` : `${inherit}: ${shown.join(", ") || "every score"}`} overridden={own} onReset={() => onChange(null)} wide={own}>
        {own ? (
          <Checks value={value} onChange={(x) => onChange(x)} options={[...new Set([...all, ...value!])].map((k) => ({ value: k, label: k }))} />
        ) : (
          <button className="btn-secondary text-xs" disabled={!all.length} onClick={() => onChange(shown.length ? shown : all)}>Choose here</button>
        )}
      </Row>
    </Group>
  );
}


/** The ``information`` block: what the human and the Assistant each know (see the Information split guide). */
export function InformationRows({ value, onChange, inherit }: { value: any; onChange: (v: any) => void; inherit: string }) {
  const [more, setMore] = useState(false);
  const info = value ?? {};
  const emit = (n: any) => onChange(Object.keys(n).length ? n : null);
  const set = (section: string, k: string, x: any) => {
    const sec = { ...(info[section] ?? {}) };
    if (x === null || x === undefined || x === "" || (Array.isArray(x) && !x.length)) delete sec[k];
    else sec[k] = x;
    const n = { ...info, [section]: sec };
    if (!Object.keys(sec).length) delete n[section];
    emit(n);
  };
  const setTop = (k: string, x: any) => {
    const n = { ...info };
    if (x === null || x === undefined || x === "" || (Array.isArray(x) && !x.length)) delete n[k];
    else n[k] = x;
    emit(n);
  };
  const sel = (section: string, k: string, label: string, opts: string[]) => (
    <Select label={label} value={info[section]?.[k] ?? ""} onChange={(x) => set(section, k, x)} options={[{ value: "", label: inherit }, ...opts]} />
  );
  const yesNo = (v: any, put: (x: boolean | null) => void, label: string) => (
    <Select label={label} value={v === undefined || v === null ? "" : v ? "yes" : "no"} onChange={(x) => put(x === "" ? null : x === "yes")} options={[{ value: "", label: inherit }, { value: "yes", label: "Yes" }, { value: "no", label: "No" }]} />
  );
  const num = (section: string, k: string, label: string, step: number, max?: number) => (
    <Stepper label={label} value={info[section]?.[k] ?? null} nullable placeholder={inherit.toLowerCase()} step={step} min={0} max={max} onChange={(x) => set(section, k, x)} />
  );
  const parts = ["full", "weights", "values", "none"];
  const pn = (k: string) => `information.past_negotiations.${k}`;
  const choices = ["same", "similar", "any"];
  const agentSel = (k: "self_agent" | "opponent_agent", label: string) => {
    const a = info.past_negotiations?.[k];
    const m = typeof a === "string" ? a : a?.mode ?? "";
    return (
      <div className="flex flex-wrap items-center gap-2">
        <Select label={label} value={m} onChange={(x) => set("past_negotiations", k, x ? { ...(typeof a === "object" && a ? a : {}), mode: x } : null)} options={[{ value: "", label: `${inherit} (variable)` }, { value: "same", label: "Same agent" }, { value: "variable", label: "Variable" }, { value: "runtime", label: k === "self_agent" ? "At run time: the Assistant on autopilot" : "At run time: the opponent faced" }]} />
        {m && m !== "runtime" && (
          <Tags label={`${label}: from`} value={typeof a === "object" && a ? a.agents : undefined} onChange={(x) => set("past_negotiations", k, { ...(typeof a === "object" && a ? a : {}), mode: m, agents: x })} placeholder="Any standard negotiator" suggestions={["BoulwareTBNegotiator", "LinearTBNegotiator", "ConcederTBNegotiator", "NaiveTitForTatNegotiator", "AspirationNegotiator", "HybridWithTextNegotiator"]} />
        )}
      </div>
    );
  };
  return (
    <>
      <Row label="Simulated past negotiations" help="information.past_negotiations.enabled" hint="information.past_negotiations.enabled: Yes uses past negotiations of the scenario (its own file, else simulated; 10 unless Past negotiations says how many), all for the Assistant unless Participant's share is set; No uses none. Past-negotiation settings merge from the general settings to the project and the study">
        {yesNo(info.past_negotiations?.enabled, (x) => set("past_negotiations", "enabled", x), "Simulated past negotiations")}
      </Row>
      <Row label="Participant knows" help="information.preferences.human" hint="information.preferences.human: which part of their own preferences the participant sees">{sel("preferences", "human", "Participant knows", parts)}</Row>
      <Row label="Assistant knows" help="information.preferences.assistant" hint="information.preferences.assistant: which part of the participant's preferences the Assistant knows">{sel("preferences", "assistant", "Assistant knows", parts)}</Row>
      <Row label="Value on disagreement" help="information.preferences.reserved_value" hint="information.preferences.reserved_value: who knows it">{sel("preferences", "reserved_value", "Value on disagreement", ["both", "human", "assistant", "none"])}</Row>
      <Row label="Past negotiations" help="information.past_negotiations.count" hint="information.past_negotiations.count: records of earlier negotiations in the same scenario (0: none)">
        <Stepper label="Past negotiations" value={info.past_negotiations?.count ?? null} nullable placeholder={inherit.toLowerCase()} step={1} min={0} onChange={(x) => set("past_negotiations", "count", x)} />
      </Row>
      <Row label="Participant's share" help="information.past_negotiations.human_share" hint="information.past_negotiations.human_share: the fraction of past negotiations the participant gets; the Assistant gets the rest">
        <Stepper label="Participant's share" value={info.past_negotiations?.human_share ?? null} nullable placeholder={inherit.toLowerCase()} step={0.1} min={0} onChange={(x) => set("past_negotiations", "human_share", x == null ? x : Math.min(1, x))} />
      </Row>
      <Row label="Past preferences" help="information.past_negotiations.preferences" hint="information.past_negotiations.preferences: how the past parties' preferences relate to this negotiation's">{sel("past_negotiations", "preferences", "Past preferences", choices)}</Row>
      <Row label="Related Negotiations tool" help="information.past_negotiations.tool" hint="information.past_negotiations.tool: who gets the tool that explores the past negotiations (admins see every record; a participant sees those they hold)">
        <Select label="Related Negotiations tool" value={info.past_negotiations?.tool ?? ""} onChange={(x) => set("past_negotiations", "tool", x)} options={[{ value: "", label: `${inherit} (admins)` }, { value: "admins", label: "Admins only" }, { value: "everyone", label: "Everyone" }]} />
      </Row>
      <Row label="Market research" help="information.market_research.audience" hint="information.market_research.audience: who gets statistics about how preferences in the scenario are usually distributed">{sel("market_research", "audience", "Market research", ["none", "assistant", "human", "both"])}</Row>
      <Row label="Briefings" help="information.briefing" hint="information.briefing: private instructions for one side, added to the scenario's own" wide>
        <BriefingList value={info.briefing} onChange={(x) => setTop("briefing", x)} />
      </Row>
      <Row label="Only the participant may set" help="information.control.human_only_issues" hint="information.control.human_only_issues: issues the Assistant may only suggest values for">
        <Tags label="Only the participant may set" value={info.control?.human_only_issues} onChange={(x) => set("control", "human_only_issues", x)} placeholder="price" />
      </Row>
      <Row label="Only the participant may" help="information.control.human_only_actions" hint="information.control.human_only_actions: actions the Assistant may only suggest" wide>
        <Checks value={info.control?.human_only_actions} onChange={(x) => set("control", "human_only_actions", x)} columns={2} options={[{ value: "send", label: "Send an offer" }, { value: "accept", label: "Accept" }, { value: "end", label: "End the negotiation" }]} />
      </Row>
      <Row label="More information settings" hint="Briefing sources, past-negotiation simulation, market research details, deal values with partial preferences">
        <button type="button" className="btn-ghost text-xs" aria-expanded={more} onClick={() => setMore(!more)} data-information-more>{more ? "Hide" : "Show"}</button>
      </Row>
      {more && (
        <>
          <Row label="Use the scenario's briefing" help="information.use_scenario_briefing" hint="information.use_scenario_briefing: add the briefing of the scenario's _info.yaml">{yesNo(info.use_scenario_briefing, (x) => setTop("use_scenario_briefing", x), "Use the scenario's briefing")}</Row>
          <Row label="Scenario briefings go to" help="information.briefing_audience" hint="information.briefing_audience: give every scenario briefing to this side instead of the one it names">
            <Select label="Scenario briefings go to" value={info.briefing_audience ?? ""} onChange={(x) => setTop("briefing_audience", x)} options={[{ value: "", label: `${inherit} (as written)` }, "human", "assistant", "both"]} />
          </Row>
          <Row label="Deal values with partial preferences" help="information.preferences.show_totals_to_partial" hint="information.preferences.show_totals_to_partial: show utilities to a party that knows only part of the preferences">{yesNo(info.preferences?.show_totals_to_partial, (x) => set("preferences", "show_totals_to_partial", x), "Deal values with partial preferences")}</Row>
          <Row label="Opponent's past preferences" help="information.past_negotiations.opponent_preferences" hint={`${pn("opponent_preferences")}: the same as Past preferences, for the opponent's side only (empty: as Past preferences)`}>{sel("past_negotiations", "opponent_preferences", "Opponent's past preferences", choices)}</Row>
          <Row label="Your side's past preferences" help="information.past_negotiations.self_preferences" hint={`${pn("self_preferences")}: the same, for the participant's side only (empty: as Past preferences)`}>{sel("past_negotiations", "self_preferences", "Your side's past preferences", choices)}</Row>
          <Row label="Your side's past value on disagreement" help="information.past_negotiations.self_reserved" hint={`${pn("self_reserved")}: empty: same with the same preferences, else similar`}>{sel("past_negotiations", "self_reserved", "Your side's past value on disagreement", choices)}</Row>
          <Row label="Opponent's past value on disagreement" help="information.past_negotiations.opponent_reserved" hint={`${pn("opponent_reserved")}: empty: same with the same preferences, else similar`}>{sel("past_negotiations", "opponent_reserved", "Opponent's past value on disagreement", choices)}</Row>
          <Row label="Your side's past agent" help="information.past_negotiations.self_agent" hint={`${pn("self_agent")}: who negotiated for the participant's side`} wide>{agentSel("self_agent", "Your side's past agent")}</Row>
          <Row label="Opponent's past agent" help="information.past_negotiations.opponent_agent" hint={`${pn("opponent_agent")}: who negotiated for the opponent`} wide>{agentSel("opponent_agent", "Opponent's past agent")}</Row>
          <Row label="Keep in a record" help="information.past_negotiations.keep" hint={`${pn("keep")}: full (every message with its text) or offers (only the offers)`}>{sel("past_negotiations", "keep", "Keep in a record", ["full", "offers"])}</Row>
          <Row label="Opponent in the tool" help="information.past_negotiations.tool_opponent" hint={`${pn("tool_opponent")}: show participants the opponent's utilities and values on disagreement (and the 2D plot) in Related Negotiations`}>{yesNo(info.past_negotiations?.tool_opponent, (x) => set("past_negotiations", "tool_opponent", x), "Opponent in the tool")}</Row>
          <Row label="How different is similar" help="information.past_negotiations.noise" hint={`${pn("noise")}: how far "similar" preferences move (0: the same, 1: very different)`}>{num("past_negotiations", "noise", "How different is similar", 0.05, 1)}</Row>
          <Row label="Give every record to both" help="information.past_negotiations.shared" hint={`${pn("shared")}: both get every past negotiation (the share is then ignored)`}>{yesNo(info.past_negotiations?.shared, (x) => set("past_negotiations", "shared", x), "Give every record to both")}</Row>
          <Row label="Who gets which records" help="information.past_negotiations.assignment" hint={`${pn("assignment")}: random (per participant and round) or first (the participant gets the first ones)`}>{sel("past_negotiations", "assignment", "Who gets which records", ["random", "first"])}</Row>
          <Row label="Utilities in a record" help="information.past_negotiations.utilities" hint={`${pn("utilities")}: whose utilities a record shows`}>{sel("past_negotiations", "utilities", "Utilities in a record", ["own", "both", "none"])}</Row>
          <Row label="Rounds of a simulated negotiation" help="information.past_negotiations.n_steps" hint={pn("n_steps")}>{num("past_negotiations", "n_steps", "Rounds of a simulated negotiation", 5)}</Row>
          <Row label="Simulated negotiators" help="information.past_negotiations.negotiators" hint={`${pn("negotiators")}: the negmas negotiators that play the simulated negotiations`}>
            <Tags label="Simulated negotiators" value={info.past_negotiations?.negotiators} onChange={(x) => set("past_negotiations", "negotiators", x)} placeholder="BoulwareTBNegotiator" suggestions={["BoulwareTBNegotiator", "LinearTBNegotiator", "ConcederTBNegotiator", "NaiveTitForTatNegotiator"]} />
          </Row>
          <Row label="Use the scenario's own records" help="information.past_negotiations.use_scenario_file" hint={`${pn("use_scenario_file")}: use _past_negotiations.yaml of the scenario folder when it has one`}>{yesNo(info.past_negotiations?.use_scenario_file, (x) => set("past_negotiations", "use_scenario_file", x), "Use the scenario's own records")}</Row>
          <Row label="Simulation seed" help="information.past_negotiations.seed" hint={`${pn("seed")}: an extra seed (the scenario's name is always part of it)`}>{num("past_negotiations", "seed", "Simulation seed", 1)}</Row>
          <Row label="Market research describes" help="information.market_research.sides" hint="information.market_research.sides: whose preferences it describes">{sel("market_research", "sides", "Market research describes", ["opponent", "own", "both"])}</Row>
          <Row label="Market research profiles" help="information.market_research.samples" hint="information.market_research.samples: how many plausible preference profiles it is computed from">{num("market_research", "samples", "Market research profiles", 10)}</Row>
          <Row label="Market research spread" help="information.market_research.noise" hint="information.market_research.noise: how spread out the profiles are">{num("market_research", "noise", "Market research spread", 0.05, 1)}</Row>
        </>
      )}
    </>
  );
}

/** A study's own ``hosted:`` block (Self-hosted mode); it replaces the project's whole block. */
function HostedOverride({ value, onChange }: { value: any; onChange: (v: any) => void }) {
  const v = value ?? null;
  const put = (k: string, x: any) => {
    const n = { ...(v ?? {}) };
    if (x == null || x === "") delete n[k];
    else n[k] = x;
    onChange(Object.keys(n).length ? n : null);
  };
  const yn = (k: string, label: string) => (
    <Select label={label} value={v?.[k] === undefined ? "" : v[k] ? "yes" : "no"} onChange={(x) => put(k, x === "" ? null : x === "yes")} options={[{ value: "", label: "Not self-hosted (default)" }, { value: "yes", label: "Yes" }, { value: "no", label: "No" }]} />
  );
  return (
    <Group title="Self-hosted mode" id="setting-study-hosted" footer="hosted: in study.yaml. Set, it replaces the project's block as a whole (keys left empty take the defaults, not the project's values); empty, the study follows the project (Self-hosted page).">
      <Row label="Own self-hosted mode" help="hosted" hint="Give this study its own hosted: block">
        <Select label="Own self-hosted mode" value={v ? "own" : ""} onChange={(x) => onChange(x ? { assistants: false, opponents: false } : null)} options={[{ value: "", label: "As the project" }, { value: "own", label: "This study's own" }]} />
      </Row>
      {v && (
        <>
          <Row label="Assistants are self-hosted">{yn("assistants", "Assistants are self-hosted")}</Row>
          <Row label="Opponents are self-hosted">{yn("opponents", "Opponents are self-hosted")}</Row>
          <Row label="Time limit per call (s)"><Stepper label="Time limit per call" value={v.timeout ?? null} nullable placeholder="default" min={1} max={600} onChange={(x) => put("timeout", x)} /></Row>
          <Row label="Failures before an opponent walks away"><Stepper label="Failures before walking away" value={v.max_failures ?? null} nullable placeholder="default" min={1} max={20} onChange={(x) => put("max_failures", x)} /></Row>
        </>
      )}
    </Group>
  );
}

/** ``normalisation.reference`` of a project: the games whose medians scale the unbounded criteria of its scores. */
function NormalisationGroup({ value, onChange, studies }: { value: any; onChange: (v: any) => void; studies: string[] }) {
  const ref = value?.reference ?? {};
  const st: string[] = ref.studies == null ? [] : ([] as string[]).concat(ref.studies);
  const put = (k: string, x: any) => {
    const r = { ...ref };
    if (x == null || x === "" || (Array.isArray(x) && !x.length)) delete r[k];
    else r[k] = x;
    const n = { ...(value ?? {}) };
    if (Object.keys(r).length) n.reference = r;
    else delete n.reference;
    onChange(Object.keys(n).length ? n : null);
  };
  return (
    <Group title="Reference games" footer="normalisation.reference (project only). Freezing the reference (hani2 scores freeze) records the medians these games give; until then the scales are provisional.">
      <Row label="Studies" help="normalisation.reference" hint="The studies whose games give the reference medians (none ticked: every study of the project)" wide>
        <Checks value={st} onChange={(x) => put("studies", x)} options={[...new Set([...studies, ...st])].map((x) => ({ value: x, label: x }))} />
      </Row>
      <Row label="Games until" help="normalisation.reference" hint="Only games started on or before this date (empty: all)">
        <TextField label="Games until" type="date" className="w-40" value={ref.end ?? ""} onChange={(x) => put("end", x)} />
      </Row>
    </Group>
  );
}

/** ``information.briefing`` as a list of private instructions, each for the participant, the Assistant or both,
 *  and optionally one role. Entries with more than that (``constraints``, ``pin``) are kept as they are. */
function BriefingList({ value, onChange }: { value: any; onChange: (v: any) => void }) {
  const toList = (raw: any): any[] => {
    if (raw == null) return [];
    if (typeof raw === "string") return raw.trim() ? [{ text: raw }] : [];
    if (Array.isArray(raw)) return raw.flatMap(toList);
    if (typeof raw === "object") {
      if ("text" in raw || "constraints" in raw || "to" in raw) return [raw];
      return Object.entries(raw).flatMap(([role, v]) => toList(v).map((e) => ({ role, ...e })));
    }
    return [];
  };
  const list = toList(value);
  const put = (n: any[]) => onChange(n.length ? n : null);
  const edit = (i: number, k: string, x: any) => put(list.map((e, j) => (j === i ? (x === "" || x == null ? (({ [k]: _, ...r }) => r)(e) : { ...e, [k]: x }) : e)));
  return (
    <div className="flex w-full flex-col gap-2" data-briefings>
      {list.map((e, i) => (
        <div key={i} className="flex flex-col gap-1.5 rounded-lg border border-line p-2">
          <TextArea label={`Briefing ${i + 1}`} value={e.text ?? ""} rows={2} onChange={(x) => edit(i, "text", x)} placeholder="Your manager will not approve a rent above 3200." />
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Select label="For" value={e.to ?? ""} onChange={(x) => edit(i, "to", x)} options={[{ value: "", label: "The participant (default)" }, { value: "human", label: "The participant" }, { value: "assistant", label: "The Assistant" }, { value: "both", label: "Both" }]} />
            <TextField label="Role" value={e.role ?? ""} onChange={(x) => edit(i, "role", x)} placeholder="any role" className="w-32" />
            {(e.constraints || e.pin) && <span className="text-muted">has {[e.constraints && "constraints", e.pin && "pin"].filter(Boolean).join(" and ")}: edit those in the file below</span>}
            <button type="button" className="btn-ghost ml-auto px-1.5 text-bad" onClick={() => put(list.filter((_, j) => j !== i))}>Remove</button>
          </div>
        </div>
      ))}
      <button type="button" className="btn-secondary self-start text-xs" onClick={() => put([...list, { text: "" }])}>
        <Plus size={13} /> Add a briefing
      </button>
    </div>
  );
}

function ExtraGroup({ data, keys, onChange, prefix, reserved = [] }: { data: any; keys: string[]; onChange: (k: string, v: any) => void; prefix: string; reserved?: string[] }) {
  const [k, setK] = useState("");
  const taken = reserved.includes(k);
  return (
    <Group title="Custom variables" footer={`Other keys of the file; texts use them as {{${prefix}_<key>}}.`}>
      {keys.map((x) => (
        <Row key={x} label={<code className="text-[0.8rem]">{x}</code>} hint={`{{${prefix}_${x}}}`}>
          {typeof data[x] === "object" ? <span className="text-xs text-muted">{JSON.stringify(data[x])}</span> : <TextField label={x} value={String(data[x] ?? "")} onChange={(v) => onChange(x, v)} commit="blur" className="w-52" />}
          <button className="btn-ghost px-1.5 text-xs text-bad" onClick={() => onChange(x, undefined)}>Remove</button>
        </Row>
      ))}
      <Row label="Add a variable">
        <TextField label="New variable name" value={k} onChange={setK} className="w-40" placeholder="sponsor" />
        <button className="btn-secondary" disabled={!/^[A-Za-z0-9_]+$/.test(k) || keys.includes(k) || taken} onClick={() => (onChange(k, ""), setK(""))}>
          <Plus size={14} /> Add
        </button>
        {taken && <span className="text-xs text-warn" data-reserved-name>{k} is a setting: set it with its row above, or in the file below.</span>}
      </Row>
    </Group>
  );
}

function SaveRow({ dirty, save, where }: { dirty: boolean; save: () => void; where: string }) {
  return (
    <div className="sticky bottom-0 z-10 -mx-4 flex items-center justify-end gap-2 border-t border-line bg-paper/85 px-4 py-3 backdrop-blur sm:-mx-8 sm:px-8">
      <span className="mr-auto truncate text-xs text-muted">{dirty ? `Unsaved changes to ${where}` : where}</span>
      <button className="btn-primary" onClick={save} disabled={!dirty}>
        <Save size={15} /> Save
      </button>
    </div>
  );
}

/* ---------- a project ---------- */
/** The whole project.yaml / study.yaml as text: every key, also those without a row above. The
 *  server checks it as it checks the rows (and refuses what they would refuse). */
function RawYaml({ url, text, file, dirty, onSaved }: { url: string; text: string; file: string; dirty: boolean; onSaved: () => void }) {
  return (
    <RawFile
      id={`raw-${file.replace(".", "-")}`}
      title={`${file} as YAML`}
      text={text ?? ""}
      load={() => api(url).then((r: any) => String(r.yaml ?? ""))}
      parse={() => ""}
      locked={dirty}
      lockedNote="Save or discard the changes above first: both write this file."
      footer="Every key of the file. The server checks it when you save (unknown methods, a mode that disagrees with the pools, scores, …) and refuses it with the reason."
      save={async (t) => {
        try {
          await api(url, { method: "PUT", body: { yaml: t } });
          toast(`Saved ${file}`);
          onSaved();
        } catch (e: any) {
          toast(e.message, "error");
          throw e;
        }
      }}
    />
  );
}

export function ProjectView({ name }: { name: string }) {
  const [d, setD] = useState<any>(null);
  const [data, setData] = useState<any>(null);
  const [dirty, setDirty] = useState(false);
  const [meta, setMeta] = useState<any>(null);
  const [newStudy, setNewStudy] = useState({ name: "", type: "prolific" });
  const [scoresVersion, setScoresVersion] = useState(0);
  const nav = useNav();
  const { reload } = useLayer();
  const url = `/api/admin/projects/${encodeURIComponent(name)}`;
  const load = () =>
    api(url).then((r) => {
      setD(r);
      setData(dataOf(r, PROJECT_FIELDS));
      setDirty(false);
    }).catch((e) => toast(e.message, "error"));
  // a score endpoint rewrote project.yaml: take its new ``scores`` into the unsaved data
  const refreshScores = () =>
    api(url).then((r) => {
      setScoresVersion((x) => x + 1);
      setData((x: any) => withScores(x, "defaults", r));
    }).catch((e) => toast(e.message, "error"));
  useEffect(() => {
    load();
    api("/api/admin/meta").then(setMeta).catch(() => {});
  }, [name]);
  if (!d || !data) return <Spinner />;
  const set = (k: string, v: any) => {
    setDirty(true);
    setData((x: any) => {
      const n = { ...x };
      if (v === undefined) delete n[k];
      else n[k] = v;
      return n;
    });
  };
  const save = async () => {
    try {
      await api(`/api/admin/projects/${encodeURIComponent(name)}`, { method: "PUT", body: { data } });
      toast("Saved project.yaml");
      load();
    } catch (e: any) {
      toast(e.message, "error");
    }
  };
  const isDefault = name === "default";
  return (
    <>
      <div className="mb-5 flex items-center gap-3">
        <Tile icon={FolderKanban} color="bg-you" size={20} />
        <div>
          <div className="text-lg font-semibold">{data.full_name || name}</div>
          <div className="text-xs text-muted">{shortPath(d.path) || (isDefault ? "default project: settings folder" : "")}</div>
        </div>
      </div>
      {d.errors?.length > 0 && <Note tone="warn">{d.errors.join(" · ")}</Note>}
      {isDefault && <Note>The default project uses the settings folder as its settings layer; its studies include the old experiment folders. It has no project.yaml to edit.</Note>}
      <Group title="Project" footer="project.yaml">
        <InfoRow label="Name" value={name} hint="{{project_name}}; the folder name" />
        <Row label="Full name" hint="{{project_full_name}}"><TextField label="Full name" value={data.full_name} onChange={(v) => set("full_name", v)} /></Row>
        <Row label="Short description" hint="{{project_short_description}}"><TextField label="Short description" value={data.short_description} onChange={(v) => set("short_description", v)} /></Row>
        <Row label="Link" hint="{{project_link}}"><TextField label="Link" value={data.link} onChange={(v) => set("link", v)} placeholder="https://…" /></Row>
        <Row label="Year" hint="{{project_year}}"><Stepper label="Year" value={data.year ?? null} nullable min={2000} max={2100} onChange={(v) => set("year", v ?? undefined)} /></Row>
        <Row label="Kind" help="kind" hint="What the project evaluates"><Select label="Kind" value={data.kind ?? "none"} onChange={(v) => set("kind", v)} options={KINDS} /></Row>
        <Row label="Organizer" hint="{{organizer}}"><TextField label="Organizer" value={data.organizer} onChange={(v) => set("organizer", v)} /></Row>
        <Row label="Contact" hint="{{contact}}"><TextField label="Contact" value={data.contact} onChange={(v) => set("contact", v)} placeholder="lab@example.org" /></Row>
      </Group>
      <DefaultsGroup title="Defaults for its studies" value={data.defaults} onChange={(v) => set("defaults", v)} meta={meta} inherit="Default" ed={d.editor} effective={d.study_mode_effective} kind={data.kind ?? "none"} />
      <SchedulingGroup value={data.scheduling} onChange={(v) => set("scheduling", v)} inherit="Default" k={data.defaults?.n_required ?? d.editor?.inherited?.n_required} layer={`project:${name}`} version={d} live={liveMode(data.defaults, d.editor, data.kind ?? "none")} />
      {!isDefault && (
        <>
          <ScoresGroup project={name} onChange={refreshScores} />
          <NormalisationGroup value={data.defaults?.normalisation} onChange={(x) => set("defaults", putKey(data.defaults, "normalisation", x))} studies={d.studies.map((st: any) => st.name)} />
          <ScoresEnabledGroup value={data.defaults?.scores_enabled} onChange={(x) => set("defaults", putKey(data.defaults, "scores_enabled", x))} project={name} inherit="Default" version={scoresVersion} />
          <LeaderboardSettings value={data.defaults?.leaderboard} onChange={(x) => set("defaults", putKey(data.defaults, "leaderboard", x))} project={name} kind={data.kind ?? "none"} info={d.editor?.leaderboard} studies={d.studies.map((s: any) => s.name)} version={scoresVersion} />
        </>
      )}
      <ExtraGroup data={data} keys={extraKeys(data, PROJECT_FIELDS, "defaults")} onChange={set} prefix="project" reserved={meta?.setting_keys?.project} />
      {!isDefault && <RawYaml url={url} text={d.yaml} file="project.yaml" dirty={dirty} onSaved={load} />}
      <Group title={`Studies (${d.studies.length})`}>
        {d.studies.map((s: any) => (
          <Disclosure
            key={s.name}
            icon={<Tile icon={FlaskConical} color={s.type === "prolific" ? "bg-good" : s.type === "online" ? "bg-opponent" : "bg-warn"} />}
            label={s.title ? `${s.name} — ${s.title}` : s.name}
            hint={[TYPES.find((t) => t.value === s.type)?.label, s.start && `${s.start}${s.end ? ` → ${s.end}` : ""}`, s.default && "default study", s.legacy && "experiment folder"].filter(Boolean).join(" · ")}
            value={`${s.participants} participants`}
            title={s.name}
            render={() => <StudyView project={name} study={s.name} />}
          />
        ))}
        <Row label="New study" hint="Letters, digits, '.', '_' and '-'">
          <TextField label="New study name" value={newStudy.name} onChange={(v) => setNewStudy({ ...newStudy, name: v })} className="w-36" placeholder="run-01" />
          <Select label="New study type" value={newStudy.type} onChange={(v) => setNewStudy({ ...newStudy, type: v })} options={TYPES} />
          <button
            className="btn-primary"
            disabled={!newStudy.name}
            onClick={async () => {
              try {
                await api(`/api/admin/projects/${encodeURIComponent(name)}/studies/${encodeURIComponent(newStudy.name)}`, { method: "PUT", body: { data: { type: newStudy.type } } });
                toast(`Created study ${newStudy.name}`);
                const s = newStudy.name;
                setNewStudy({ name: "", type: "prolific" });
                await load();
                reload();
                nav.push({ title: s, render: () => <StudyView project={name} study={s} /> });
              } catch (e: any) {
                toast(e.message, "error");
              }
            }}
          >
            <Plus size={15} /> Create
          </button>
        </Row>
      </Group>
      {!isDefault && <SaveRow dirty={dirty} save={save} where={`projects/${name}/project.yaml`} />}
    </>
  );
}

/* ---------- a study ---------- */
export function StudyView({ project, study }: { project: string; study: string }) {
  const [d, setD] = useState<any>(null);
  const [data, setData] = useState<any>(null);
  const [dirty, setDirty] = useState(false);
  const [meta, setMeta] = useState<any>(null);
  const [scoresVersion, setScoresVersion] = useState(0);
  const url = `/api/admin/projects/${encodeURIComponent(project)}/studies/${encodeURIComponent(study)}`;
  const load = () =>
    api(url).then((r) => {
      setD(r);
      setData(dataOf(r, STUDY_FIELDS));
      setDirty(false);
    }).catch((e) => toast(e.message, "error"));
  const refreshScores = () =>
    api(url).then((r) => {
      setScoresVersion((x) => x + 1);
      setData((x: any) => withScores(x, "overrides", r));
    }).catch((e) => toast(e.message, "error"));
  useEffect(() => {
    load();
    api("/api/admin/meta").then(setMeta).catch(() => {});
  }, [project, study]);
  if (!d || !data) return <Spinner />;
  const set = (k: string, v: any) => {
    setDirty(true);
    setData((x: any) => {
      const n = { ...x };
      if (v === undefined || v === "") delete n[k];
      else n[k] = v;
      return n;
    });
  };
  const save = async () => {
    try {
      const r = await api(url, { method: "PUT", body: { data } });
      toast("Saved study.yaml");
      load();
      return r;
    } catch (e: any) {
      toast(e.message, "error");
    }
  };
  const t = (k: string, label: string, hint?: string, ph?: string) => (
    <Row label={label} hint={hint}>
      <TextField label={label} value={data[k] ?? ""} onChange={(v) => set(k, v)} placeholder={ph} />
    </Row>
  );
  const links: Record<string, string> = d.links ?? {};
  const order = ["prolific", "participant", "session_code", "play", "app"];
  return (
    <>
      <div className="mb-5 flex items-center gap-3">
        <Tile icon={FlaskConical} color="bg-good" size={20} />
        <div className="min-w-0">
          <div className="text-lg font-semibold">{data.title || study}</div>
          <div className="truncate text-xs text-muted">{project}/{study} · {shortPath(d.path)}</div>
        </div>
      </div>
      {d.errors?.length > 0 && <Note tone="warn">{d.errors.join(" · ")}</Note>}
      <Group title="Participant links" footer="Give these to participants. The address comes from Public address (General) or HANI2_PUBLIC_URL." id="setting-study-links">
        {order.filter((k) => links[k]).concat(Object.keys(links).filter((k) => !order.includes(k))).map((k) => (
          <Row key={k} label={LINK_LABELS[k]?.[0] ?? k} hint={LINK_LABELS[k]?.[1]} wide>
            <CopyField value={links[k]} label={LINK_LABELS[k]?.[0] ?? k} open={k === "play" || k === "app"} />
          </Row>
        ))}
      </Group>
      <Group title="Results">
        <InfoRow label="Participants" value={d.participants ?? 0} />
        {d.results_rows !== undefined && <InfoRow label="Negotiations recorded" value={d.results_rows} />}
        <Row label="Results, events and recordings" hint="Open the console inside this study to see its results">
          <a className="btn-secondary text-xs" href={`${BASE.replace(/\/s\/[^/]+\/[^/]+$/, "")}/s/${project}/${study}/admin#results`}>
            <BookOpen size={13} /> Open in this study
          </a>
        </Row>
      </Group>
      <Balance project={project} study={study} />
      <Group title="Study" footer="study.yaml">
        <Row label="Type" help="type" hint="How participants arrive"><Select label="Type" value={data.type ?? "prolific"} onChange={(v) => set("type", v)} options={TYPES} /></Row>
        {t("title", "Title", "{{study_title}}", "January run")}
        {t("link", "Link", "{{study_link}}", "https://…")}
        <Row label="Year" hint="{{study_year}} (else the start date's year)"><Stepper label="Year" value={data.year ?? null} nullable min={2000} max={2100} onChange={(v) => set("year", v ?? undefined)} /></Row>
        <Row label="Start / end"><TextField label="Start" type="date" className="w-40" value={data.start ?? ""} onChange={(v) => set("start", v)} /><TextField label="End" type="date" className="w-40" value={data.end ?? ""} onChange={(v) => set("end", v)} /></Row>
        {t("organizer", "Organizer", "{{organizer}}; empty: the project's")}
        {t("contact", "Contact", "{{contact}}; empty: the project's")}
      </Group>
      <Group title="Completion" footer="PROLIFIC_COMPLETION_CODE and the completion URL environment variables win over these.">
        {data.type === "prolific" && t("prolific_study_id", "Prolific study id")}
        {t("completion_code", "Completion code", "{{completion_code}}")}
        {t("completion_url", "Completion URL", "Where participants go at the end; may use {pid} and {{variables}}", "https://app.prolific.com/submissions/complete?cc=…")}
        <Row label="End text" hint="Shown on the last page (Markdown)" wide>
          <TextArea label="End text" value={data.end_text ?? ""} rows={4} onChange={(v) => set("end_text", v)} />
        </Row>
      </Group>
      <DefaultsGroup title="Overrides of the project's defaults" value={data.overrides} onChange={(v) => set("overrides", v)} meta={meta} inherit="Project" ed={d.editor} effective={d.study_mode_effective} />
      <SchedulingGroup value={data.scheduling} onChange={(v) => set("scheduling", v)} inherit="Project" effective={d.scheduling_effective} k={data.overrides?.n_required ?? d.editor?.inherited?.n_required} layer={`study:${project}/${study}`} version={d} inherited={d.editor?.inherited?.scheduling} live={liveMode(data.overrides, d.editor)} />
      <ScoresGroup project={project} study={study} onChange={refreshScores} />
      <ScoresEnabledGroup value={data.overrides?.scores_enabled} onChange={(x) => set("overrides", putKey(data.overrides, "scores_enabled", x))} project={project} study={study} inherit="Project" version={scoresVersion} />
      <LeaderboardSettings value={data.overrides?.leaderboard} onChange={(x) => set("overrides", putKey(data.overrides, "leaderboard", x))} project={project} study={study} kind={d.editor?.kind ?? "none"} info={d.editor?.leaderboard} version={scoresVersion} />
      <HostedOverride value={data.overrides?.hosted} onChange={(x) => set("overrides", putKey(data.overrides, "hosted", x))} />
      <ExtraGroup data={data} keys={extraKeys(data, STUDY_FIELDS, "overrides")} onChange={set} prefix="study" reserved={meta?.setting_keys?.study} />
      <RawYaml url={url} text={d.yaml} file="study.yaml" dirty={dirty} onSaved={load} />
      <SaveRow dirty={dirty} save={save} where={`study.yaml of ${project}/${study}`} />
    </>
  );
}

const short = (spec: string) => String(spec).split(":").pop()!.split(".").pop() || String(spec);

/** A small count table (rows × columns), the largest counts strongest. */
function CountGrid({ rows, cols, cell, label }: { rows: string[]; cols: string[]; cell: (r: string, c: string) => number | null; label: string }) {
  const max = Math.max(1, ...rows.flatMap((r) => cols.map((c) => cell(r, c) ?? 0)));
  return (
    <div className="overflow-x-auto px-4 py-3">
      <table className="text-xs" aria-label={label}>
        <thead>
          <tr>
            <th />
            {cols.map((c) => <th key={c} className="px-1.5 pb-1 text-left font-medium text-muted" title={c}>{short(c)}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r}>
              <th className="pr-2 text-left font-medium text-muted" title={r}>{short(r)}</th>
              {cols.map((c) => {
                const n = cell(r, c);
                return (
                  <td key={c} className="tnum min-w-[2.25rem] rounded px-1.5 py-1 text-center" style={n === null ? undefined : { background: `rgb(var(--you) / ${(0.08 + (0.5 * n) / max).toFixed(2)})` }}>
                    {n === null ? <span className="text-muted">–</span> : n}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The Paired part of the balance report: cells, matches per Assistant, positions, fallbacks, people
 *  who could not complete (``paired`` of the balance endpoint; absent in a Solo study). */
function PairedBalance({ p }: { p: any }) {
  const cells: Record<string, number> = p.cells ?? {};
  const parsed = Object.entries(cells).map(([k, n]) => {
    const [scen, l = "", r = ""] = k.split("|");
    return { scen, a: l.replace(/@0$/, ""), b: r.replace(/@1$/, ""), n };
  });
  const scenarios = [...new Set(parsed.map((x) => x.scen))];
  const assistants: string[] = p.assistants ?? [];
  const max = Math.max(1, ...Object.values(p.totals ?? {}).map(Number));
  const width = Math.max(0, ...Object.values(p.positions ?? {}).map((x: any) => x.length));
  return (
    <Group title="Paired balance" id="setting-study-paired-balance" footer="Completed matches between people, by cell (scenario, the Assistant on side 0, the Assistant on side 1). The spread is the largest count minus the smallest.">
      <InfoRow label="Matches" value={`${p.matches ?? 0} completed${p.inflight ? ` · ${p.inflight} in flight` : ""}`} hint={p.pairing?.assign ? `How a match is formed: ${p.pairing.assign}` : undefined} />
      <InfoRow label="Planned cells" value={`${p.expected_cells ?? 0}${p.expected_cells ? ` · ${p.empty_cells ?? 0} still empty · spread ${p.spread?.cells ?? 0}` : ""}`} />
      <InfoRow label="AI fallbacks" value={p.fallbacks ?? 0} hint="Negotiations against an AI opponent because nobody could be paired" />
      <InfoRow label="Same-Assistant matches" value={p.same_assistant_matches ?? 0} />
      <InfoRow label="People below K" value={(p.incomplete ?? []).length} hint="Fewer than K counted negotiations: still playing, or left with nobody to meet" />
      {assistants.map((a) => (
        <Row key={a} label={<code className="text-[0.8rem]">{a}</code>} hint="matches">
          <div className="flex w-32 items-center gap-2 sm:w-48">
            <div className="h-2 flex-1 overflow-hidden rounded-full bg-line/70">
              <div className="h-full rounded-full bg-opponent" style={{ width: `${(100 * (p.totals?.[a] ?? 0)) / max}%` }} />
            </div>
            <span className="tnum w-8 text-right text-sm">{p.totals?.[a] ?? 0}</span>
          </div>
        </Row>
      ))}
      {scenarios.length > 0 && (
        <Disclosure label="Every cell" value={`${parsed.length} cells`} title="Paired cells" render={() => (
          <>
            {scenarios.map((sc) => (
              <Group key={sc} title={sc} footer="Rows: the Assistant on side 0; columns: side 1.">
                <CountGrid label={`Cells of ${sc}`} rows={assistants} cols={assistants} cell={(r, c) => parsed.find((x) => x.scen === sc && x.a === r && x.b === c)?.n ?? null} />
              </Group>
            ))}
          </>
        )} />
      )}
      {width > 0 && (
        <Disclosure label="Assistant × position" value={`spread ${p.spread?.positions ?? 0}`} title="Positions" render={() => (
          <Group footer="How often each Assistant was a person's 1st, 2nd, … Paired negotiation.">
            <CountGrid label="Positions" rows={assistants} cols={Array.from({ length: width }, (_, i) => String(i + 1))} cell={(r, c) => p.positions?.[r]?.[Number(c) - 1] ?? 0} />
          </Group>
        )} />
      )}
      {(p.incomplete ?? []).length > 0 && (
        <Disclosure label="People below K" value={String(p.incomplete.length)} title="People below K" render={() => (
          <Group>
            {p.incomplete.map((u: string) => <InfoRow key={u} label={u} value={`${p.matches_per_person?.[u] ?? 0} with people`} />)}
          </Group>
        )} />
      )}
    </Group>
  );
}

export function Balance({ project, study }: { project: string; study: string }) {
  const [b, setB] = useState<any>(undefined);
  useEffect(() => {
    api(`/api/admin/projects/${encodeURIComponent(project)}/studies/${encodeURIComponent(study)}/balance`).then(setB).catch(() => setB(null));
  }, [project, study]);
  if (b === undefined) return null;
  if (b === null) return null;
  const max = Math.max(1, ...Object.values(b.counts ?? {}).map(Number));
  return (
    <>
    <Group title="Assistant balance" footer={`Each counted human keeps one Assistant; the next human gets the least used one. Pool from ${b.source}${b.group ? ` (group ${b.group})` : ""}. Admins and guests are not counted.`} id="setting-study-balance">
      <InfoRow label="Humans assigned" value={b.humans ?? 0} />
      {Object.entries(b.counts ?? {}).map(([spec, n]: any) => (
        <Row key={spec} label={<code className="text-[0.8rem]">{spec}</code>}>
          <div className="flex w-32 items-center gap-2 sm:w-48">
            <div className="h-2 flex-1 overflow-hidden rounded-full bg-line/70">
              <div className="h-full rounded-full bg-you" style={{ width: `${(100 * n) / max}%` }} />
            </div>
            <span className="tnum w-8 text-right text-sm">{n}</span>
          </div>
        </Row>
      ))}
      {b.assignments?.length > 0 && (
        <Disclosure label="Every assignment" value={String(b.assignments.length)} title="Assignments" render={() => (
          <Group>
            {b.assignments.map((a: any) => (
              <InfoRow key={a.user} label={`${a.index ?? "–"}. ${a.user}`} value={a.assistant ?? "—"} hint={[a.assistant_group && `group ${a.assistant_group}`, a.assigned_at?.slice(0, 16)].filter(Boolean).join(" · ")} />
            ))}
          </Group>
        )} />
      )}
    </Group>
    {b.paired && <PairedBalance p={b.paired} />}
    </>
  );
}
