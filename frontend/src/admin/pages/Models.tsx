import { useCallback, useEffect, useState } from "react";
import { ArrowDown, ArrowUp, Copy, FlaskConical, ListOrdered, Plus, SlidersHorizontal, Trash2 } from "lucide-react";
import { api } from "../../api";
import { Group } from "../Group";
import { Row, Tile } from "../Row";
import { LayerPicker, lq, useLayer } from "../layer";
import { Select } from "../controls/Select";
import { TextField } from "../controls/TextField";
import { ErrorNote, Note, SaveBar, Spinner } from "../schema";
import { toast } from "../toast";
import { useConnections } from "./Connections";

export const MODEL_ENTRIES = [
  { id: "models-test", label: "Test the chains", hint: "Which entry each purpose uses now", keywords: "resolve available" },
  { id: "models-default", label: "Default model chain", hint: "Tried in order for every purpose", keywords: "provider model list fallback order" },
  { id: "models-assistant", label: "Assistant model chain", keywords: "assistant autopilot" },
  { id: "models-opponent", label: "LLM opponent model chain", keywords: "opponent negotiator" },
  { id: "models-tools", label: "Tools model chain", keywords: "tool llm" },
  { id: "models-text", label: "Offer extraction and message writing chain", keywords: "text extraction generation" },
  { id: "models-judge", label: "Evaluation judge model chain", keywords: "judge evaluation" },
  { id: "models-sequences", label: "Named model sequences", hint: "tiny, offline, small, medium, large and your own", keywords: "sequence named tiny offline small medium large disable override thinking effort" },
];

interface Entry {
  connection?: string;
  provider?: string;
  model: string;
  params?: Record<string, any>;
  label?: string;
}
/** A purpose's own chain, or the name of a sequence it uses. */
type Chains = Record<string, Entry[] | string>;
interface Seq {
  entries?: Entry[];
  description?: string;
  disabled?: boolean;
}
type Seqs = Record<string, Seq>;
const SEQ_NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;
const isRef = (v: any) => typeof v === "string" && !v.includes(":") && !v.includes(",") && SEQ_NAME.test(v.trim());

const ORDER = ["default", "assistant", "opponent", "tools", "text", "judge"];

/** "a:b" (connection or provider : model) → an entry. */
function toEntry(x: any, names: string[]): Entry {
  if (typeof x !== "string") return { ...x };
  const i = x.indexOf(":");
  const head = x.slice(0, i).trim();
  const model = x.slice(i + 1).trim();
  return names.includes(head) ? { connection: head, model } : { provider: head, model };
}

const paramsText = (p?: Record<string, any>) => Object.entries(p ?? {}).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", ");
function parseParams(t: string): Record<string, any> {
  const out: Record<string, any> = {};
  t.split(",").map((s) => s.trim()).filter(Boolean).forEach((kv) => {
    const [k, ...rest] = kv.split("=");
    const raw = rest.join("=").trim();
    if (!k.trim()) return;
    try {
      out[k.trim()] = JSON.parse(raw);
    } catch {
      out[k.trim()] = raw;
    }
  });
  return out;
}

/* ---------------- an entry's settings: thinking, effort and the common parameters ---------------- */
type Support = "yes" | "no" | "unknown";
interface EntryOptions {
  note?: string;
  params: Record<string, Support>;
  thinking: { support: Support; kind: "toggle" | "budget" | "effort" };
  effort: { support: Support; levels: string[] };
  sources: string[];
}
const EFFORT_KEYS = ["effort", "reasoning_effort", "reasoning"];
/** the common parameters with a control: key, label, input kind, hint */
const COMMON: { key: string; label: string; kind: "number" | "int" | "list"; hint: string }[] = [
  { key: "temperature", label: "Temperature", kind: "number", hint: "Randomness: 0 is the most predictable" },
  { key: "max_tokens", label: "Max output tokens", kind: "int", hint: "The longest reply (thinking included for most models)" },
  { key: "top_p", label: "Top p", kind: "number", hint: "Nucleus sampling: only the most likely tokens up to this probability" },
  { key: "top_k", label: "Top k", kind: "int", hint: "Only the k most likely tokens" },
  { key: "seed", label: "Seed", kind: "int", hint: "The same seed gives the same reply where the provider supports it" },
  { key: "stop", label: "Stop sequences", kind: "list", hint: "Comma-separated texts that end the reply" },
  { key: "frequency_penalty", label: "Frequency penalty", kind: "number", hint: "Above 0: fewer repeated words" },
  { key: "presence_penalty", label: "Presence penalty", kind: "number", hint: "Above 0: more new topics" },
  { key: "num_ctx", label: "Context length", kind: "int", hint: "Ollama: the context window in tokens" },
];
const CONTROLLED = new Set([...COMMON.map((c) => c.key), ...EFFORT_KEYS, "thinking"]);
const isPlainThinking = (v: any) => v === undefined || typeof v === "boolean" || typeof v === "number";
/** the parameters without a control of their own (kept as they are, edited as text) */
const otherParams = (p: Record<string, any>) => Object.fromEntries(Object.entries(p).filter(([k, v]) => !CONTROLLED.has(k) || (k === "thinking" && !isPlainThinking(v))));

function supportNote(s: Support | undefined, set: boolean) {
  if (s === "no") return set ? "this model does not take it: it is left out of calls" : "";
  if (s === "unknown") return "not known whether this model takes it";
  return "";
}

/** The settings of one entry: thinking and effort where the model supports them, the common parameters and any other. */
export function EntrySettings({ e, i, set }: { e: Entry; i: number; set: (e: Entry) => void }) {
  const [opts, setOpts] = useState<EntryOptions | null>(null);
  const [failed, setFailed] = useState(false);
  const target = e.connection ?? e.provider ?? "";
  useEffect(() => {
    if (!e.model || !target) return;
    let live = true;
    setFailed(false);
    api("/api/admin/models/entry-options", { body: { entry: { connection: e.connection, provider: e.provider, model: e.model } } })
      .then((o) => live && setOpts(o))
      .catch(() => live && (setOpts(null), setFailed(true)));
    return () => {
      live = false;
    };
  }, [target, e.model]);
  const p = e.params ?? {};
  const put = (patch: Record<string, any>, drop: string[] = []) => {
    const next: Record<string, any> = { ...p };
    drop.forEach((k) => delete next[k]);
    Object.entries(patch).forEach(([k, v]) => (v === undefined || v === "" || (Array.isArray(v) && !v.length) ? delete next[k] : (next[k] = v)));
    set({ ...e, params: Object.keys(next).length ? next : undefined });
  };
  const sup = (k: string): Support => (opts?.params?.[k] as Support) ?? "unknown";
  const effort = EFFORT_KEYS.map((k) => p[k]).find((v) => v !== undefined && v !== null && v !== "");
  const thinking = isPlainThinking(p.thinking) ? p.thinking : undefined;
  const tk = opts?.thinking ?? { support: "unknown" as Support, kind: "effort" as const };
  const ef = opts?.effort ?? { support: "unknown" as Support, levels: ["low", "medium", "high"] };
  const showThinking = tk.kind !== "effort" && (tk.support !== "no" || thinking !== undefined);
  const showEffort = ef.support !== "no" || effort !== undefined;
  const levels = effort && !ef.levels.includes(String(effort)) ? [...ef.levels, String(effort)] : ef.levels;
  const label = (s: string) => `Entry ${i + 1} ${s}`;
  const field = "flex flex-col gap-1 text-xs text-muted";
  const note = (t: string) => t && <span className={t.startsWith("this model") ? "text-bad" : "text-muted/80"}>{t}</span>;
  return (
    <div className="grid grid-cols-1 gap-3 border-t border-line/60 bg-paper/40 px-4 py-3 sm:grid-cols-2 lg:grid-cols-3" data-setting={`entry-${i}-settings`}>
      <div className="col-span-full text-xs text-muted">
        {failed
          ? "Could not check what this model takes; every setting is shown."
          : !opts
            ? "Checking what this model takes…"
            : opts.note
              ? `${opts.note} Empty settings use the provider's defaults.`
              : opts.sources.length
              ? `What this model takes, from ${opts.sources.join(" and ")}. Empty settings use the provider's defaults.`
              : "This model is not in the known lists: every setting is shown, and the provider may refuse some."}
      </div>
      {showThinking && (
        <label className={field}>
          Thinking
          {tk.kind === "budget" ? (
            <TextField label={label("thinking budget")} type="number" value={typeof thinking === "number" ? String(thinking) : ""} className="w-full" commit="blur"
              placeholder={thinking === true ? "on (default budget)" : "off / default"}
              onChange={(v) => put({ thinking: v.trim() === "" ? undefined : Math.max(0, Math.round(Number(v))) })} />
          ) : (
            <Select label={label("thinking")} value={thinking === undefined ? "" : thinking ? "on" : "off"} className="[&>select]:w-full"
              options={[{ value: "", label: "Model default" }, { value: "on", label: "On" }, { value: "off", label: "Off" }]}
              onChange={(v) => put({ thinking: v === "" ? undefined : v === "on" })} />
          )}
          {note(supportNote(tk.support, thinking !== undefined) || (tk.kind === "budget" ? "A token budget for reasoning (0: off)" : "Whether the model reasons before it answers"))}
        </label>
      )}
      {showEffort && (
        <label className={field}>
          Effort
          <Select label={label("effort")} value={effort ? String(effort) : ""} className="[&>select]:w-full"
            options={[{ value: "", label: "Model default" }, ...levels.map((l) => ({ value: l, label: l }))]}
            onChange={(v) => put({ effort: v || undefined }, EFFORT_KEYS)} />
          {note(supportNote(ef.support, effort !== undefined) || "How hard a reasoning model thinks")}
        </label>
      )}
      {COMMON.filter((c) => sup(c.key) !== "no" || p[c.key] !== undefined).map((c) => {
        const v = p[c.key];
        const shown = c.kind === "list" ? (Array.isArray(v) ? v.join(", ") : (v ?? "")) : v === undefined ? "" : String(v);
        return (
          <label key={c.key} className={field} title={c.hint}>
            {c.label}
            <TextField label={label(c.label.toLowerCase())} type={c.kind === "list" ? "text" : "number"} value={shown} className="w-full" commit="blur" placeholder="default"
              onChange={(t) => {
                if (c.kind === "list") return put({ [c.key]: t.split(",").map((x) => x.trim()).filter(Boolean) });
                if (t.trim() === "") return put({ [c.key]: undefined });
                const n = Number(t);
                if (!Number.isFinite(n)) return;
                put({ [c.key]: c.kind === "int" ? Math.round(n) : n });
              }} />
            {note(supportNote(sup(c.key), v !== undefined) || c.hint)}
          </label>
        );
      })}
      <label className={`${field} col-span-full`}>
        Other parameters
        <TextField label={label("other parameters")} value={paramsText(otherParams(p))} className="w-full" mono commit="blur" placeholder="name=value, … (anything else the provider takes)"
          onChange={(t) => {
            const others = otherParams(p);
            const keep = Object.fromEntries(Object.entries(p).filter(([k]) => !(k in others)));
            const next = { ...keep, ...parseParams(t) };
            set({ ...e, params: Object.keys(next).length ? next : undefined });
          }} />
      </label>
    </div>
  );
}

const SOURCE_LABEL = (s: string) =>
  s === "legacy" ? "the old single-model settings" : s === "start" ? "the start-time list (--models / HANI2_MODELS)" : s === "overrides" ? "the start-time settings file (--settings)" : s === "settings" ? "the settings folder" : s.startsWith("project:") ? `project ${s.slice(8)}` : s.startsWith("study:") ? `study ${s.slice(6)}` : s || "nowhere";

function EntryRow({ e, i, n, conns, set, move, dup, del }: { e: Entry; i: number; n: number; conns: { value: string; label: string }[]; set: (e: Entry) => void; move: (d: number) => void; dup: () => void; del: () => void }) {
  const [res, setRes] = useState<any>(null);
  const [open, setOpen] = useState(false);
  const target = e.connection ? e.connection : e.provider ? `provider:${e.provider}` : "";
  const test = async () => {
    try {
      setRes(await api("/api/admin/models/test-entry", { body: { entry: e } }));
    } catch (err: any) {
      setRes({ status: "none", error: err.message });
    }
  };
  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 px-4 py-2.5" data-setting={`entry-${i}`}>
      <span className="w-6 shrink-0 text-right font-mono text-xs text-muted">{i + 1}.</span>
      <Select
        label={`Entry ${i + 1} connection`}
        value={target}
        onChange={(v) => set(v.startsWith("provider:") ? { ...e, connection: undefined, provider: v.slice(9) } : { ...e, connection: v, provider: undefined })}
        options={conns}
        className="w-44 [&>select]:w-full"
      />
      <TextField label={`Entry ${i + 1} model`} value={e.model} onChange={(v) => set({ ...e, model: v })} className="w-52" mono placeholder="model id" />
      <button type="button" className="btn-ghost max-w-[18rem] truncate px-2 font-mono text-xs" aria-label={`Entry ${i + 1} settings`} aria-expanded={open} title="Thinking, effort, temperature and the other parameters" onClick={() => setOpen(!open)}>
        <SlidersHorizontal size={13} /> {paramsText(e.params) || "settings"}
      </button>
      <TextField label={`Entry ${i + 1} label`} value={e.label ?? ""} onChange={(v) => set({ ...e, label: v || undefined })} className="w-28" placeholder="label" />
      <span className="ml-auto flex items-center gap-0.5">
        {res && (
          <span className={`mr-1 max-w-[16rem] truncate text-xs ${res.status === "none" ? "text-bad" : "text-good"}`} title={res.error || res.skipped?.map((s: any) => s.reason).join("; ")}>
            {res.status === "none" ? res.error || res.skipped?.[0]?.reason || "not available" : res.status === "ok" ? "available" : "credentials present"}
          </span>
        )}
        <button className="btn-ghost px-1.5" aria-label="Test this entry" title="Test this entry" onClick={test}><FlaskConical size={14} /></button>
        <button className="btn-ghost px-1.5" aria-label="Move up" title="Move up" disabled={i === 0} onClick={() => move(-1)}><ArrowUp size={14} /></button>
        <button className="btn-ghost px-1.5" aria-label="Move down" title="Move down" disabled={i === n - 1} onClick={() => move(1)}><ArrowDown size={14} /></button>
        <button className="btn-ghost px-1.5" aria-label="Duplicate" title="Duplicate (same model, other parameters)" onClick={dup}><Copy size={14} /></button>
        <button className="btn-ghost px-1.5 text-bad" aria-label="Remove entry" title="Remove entry" onClick={del}><Trash2 size={14} /></button>
      </span>
      </div>
      {open && <EntrySettings e={e} i={i} set={set} />}
    </div>
  );
}

function ChainEditor({ own, conns, first, change }: { own: Entry[]; conns: { value: string; label: string }[]; first?: string; change: (e: Entry[]) => void }) {
  return (
    <>
      {own.length === 0 && <Row label="No entries yet" hint="Add the models to try, in order." />}
      {own.map((e, i) => (
        <EntryRow
          key={i}
          e={e}
          i={i}
          n={own.length}
          conns={conns}
          set={(x) => change(own.map((y, j) => (j === i ? x : y)))}
          move={(d) => {
            const a = [...own];
            [a[i], a[i + d]] = [a[i + d], a[i]];
            change(a);
          }}
          dup={() => change([...own.slice(0, i + 1), JSON.parse(JSON.stringify(e)), ...own.slice(i + 1)])}
          del={() => change(own.filter((_, j) => j !== i))}
        />
      ))}
      <div className="px-4 py-2">
        <button className="btn-ghost text-xs" onClick={() => change([...own, { connection: first, model: "" }])}>
          <Plus size={13} /> Add entry
        </button>
      </div>
    </>
  );
}

const entriesText = (entries: any[]) =>
  (entries ?? []).map((e: any, i: number) => `${i + 1}. ${e.connection ?? e.provider}:${e.model}${e.params && Object.keys(e.params).length ? ` (${paramsText(e.params)})` : ""}`).join("   ");

const clean = (entries: any[]) => (entries ?? []).map((e: any) => ({ ...e, base: undefined })) as Entry[];

export function Models() {
  const { layer } = useLayer();
  const { list, providers } = useConnections();
  const [data, setData] = useState<any>(null);
  const [draft, setDraft] = useState<Chains>({});
  const [seqs, setSeqs] = useState<Seqs>({});
  const [newName, setNewName] = useState("");
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [resolved, setResolved] = useState<any>(null);
  const names = (list ?? []).map((c) => c.name);
  const load = useCallback(() => {
    setError(null);
    return api(`/api/admin/models${lq(layer)}`)
      .then((d) => {
        setData(d);
        const own: Chains = {};
        const raw = Array.isArray(d.own) ? { default: d.own } : d.own ?? {};
        const ownSeqs: Seqs = {};
        Object.entries(raw).forEach(([k, v]: any) => {
          if (k === "sequences") {
            Object.entries(v ?? {}).forEach(([n, b]: any) => {
              if (b === null || b === false || b?.disabled) ownSeqs[n] = { disabled: true, description: b?.description };
              else if (Array.isArray(b) || typeof b === "string") ownSeqs[n] = { entries: (typeof b === "string" ? b.split(",") : b).map((x: any) => toEntry(x, names)) };
              else ownSeqs[n] = { entries: (b.entries ?? []).map((x: any) => toEntry(x, names)), description: b.description };
            });
          } else if (k.startsWith("_")) {
            // comments
          } else own[k] = isRef(v) ? v.trim() : (typeof v === "string" ? v.split(",") : v).map((x: any) => toEntry(x, names));
        });
        setDraft(own);
        setSeqs(ownSeqs);
        setDirty(false);
        setResolved(null);
      })
      .catch((e) => setError(e.message));
  }, [layer.id, names.join(",")]);
  useEffect(() => {
    if (list) load();
  }, [load, list]);
  const connOpts = [
    ...(list ?? []).map((c) => ({ value: c.name, label: `${c.name}${c.implicit ? " (implicit)" : ""}${c.harness ? ` (harness${c.harness.assistant_tools ? "" : ", completion only"})` : ""}${c.disabled ? " — disabled" : c.credentials ? "" : " — not ready"}` })),
    ...providers.filter((p) => p.offered).map((p) => ({ value: `provider:${p.id}`, label: `first ${p.label} connection` })),
  ];
  const changeSeq = (n: string, s: Seq | null) => {
    setSeqs((d) => {
      const x = { ...d };
      if (s === null) delete x[n];
      else x[n] = s;
      return x;
    });
    setDirty(true);
  };
  const body = () => {
    const out: Record<string, any> = { ...draft };
    const sq: Record<string, any> = {};
    Object.entries(seqs).forEach(([n, s]) => {
      sq[n] = s.disabled ? { disabled: true } : s.description ? { entries: s.entries ?? [], description: s.description } : s.entries ?? [];
    });
    if (Object.keys(sq).length) out.sequences = sq;
    return out;
  };
  const seqNames: string[] = Array.from(new Set([...(data?.sequences ?? []).map((x: any) => x.name), ...Object.keys(seqs)]));
  const usable = seqNames.filter((n) => !(seqs[n]?.disabled || (!seqs[n] && (data?.sequences ?? []).find((x: any) => x.name === n)?.disabled)));
  const change = (p: string, entries: Entry[] | string | null) => {
    setDraft((d) => {
      const n = { ...d };
      if (entries === null) delete n[p];
      else n[p] = entries;
      return n;
    });
    setDirty(true);
  };
  const save = async () => {
    try {
      await api(`/api/admin/models${lq(layer)}`, { method: "PUT", body: body() });
      toast(`Saved to ${layer.label}. New sessions use it.`);
      load();
    } catch (e: any) {
      toast(e.message, "error");
    }
  };
  const testAll = async () => {
    try {
      setResolved(await api(`/api/admin/models/resolve${lq(layer)}`, { body: dirty ? { chains: body() } : {} }));
    } catch (e: any) {
      toast(e.message, "error");
    }
  };
  if (error) return <><LayerPicker /><ErrorNote>{error}</ErrorNote></>;
  if (!data || !list) return <><LayerPicker /><Spinner /></>;
  return (
    <>
      <LayerPicker note="A study's chain beats its project's, which beats the start-time list (--models), which beats the settings folder's, which beats the old single-model settings." />
      {data.start && <Note>This server was started with the model list <code className="font-mono">{data.start}</code>: it replaces the settings folder's chains, but a project's or study's own chain still wins.</Note>}
      <Group
        title="Test the chains"
        id="setting-models-test"
        actions={<button className="btn-secondary text-xs" onClick={testAll}><FlaskConical size={13} /> {dirty ? "Test unsaved chains" : "Test chains"}</button>}
        footer="Each purpose uses the first available entry of its chain. A session chooses once and keeps its choice; if a call fails hard (connection, sign-in, model not found, rate limit) it moves on to the next entry, and that is recorded."
      >
        {!resolved && <Row label="Which entry each purpose uses now" hint="Checks every provider (short time-out); results are cached for a few minutes." />}
        {resolved &&
          Object.entries(resolved.purposes).map(([p, r]: any) => (
            <Row
              key={p}
              icon={<span className={`mt-1.5 inline-block h-2.5 w-2.5 rounded-full ${r.status === "none" ? "bg-bad" : r.status === "ok" ? "bg-good" : "bg-warn"}`} />}
              label={data.purposes[p] ?? p}
              hint={
                <>
                  {r.status === "none" ? <span className="text-bad">{r.error}</span> : <>#{r.position} of {SOURCE_LABEL(r.source)}{r.status === "unverified" ? " (credentials present, not checked)" : ""}</>}
                  {r.skipped?.map((s: any) => (
                    <span key={s.position} className="block">skipped #{s.position} {s.entry}: {s.reason}</span>
                  ))}
                </>
              }
            >
              <span className="font-mono text-xs text-ink">{r.connection ? `${r.connection}:${r.model}` : "—"}</span>
            </Row>
          ))}
        {resolved &&
          Object.entries(resolved.sequences ?? {}).map(([n, r]: any) => (
            <Row
              key={`seq-${n}`}
              icon={<span className={`mt-1.5 inline-block h-2.5 w-2.5 rounded-full ${r.status === "none" ? "bg-bad" : r.status === "ok" ? "bg-good" : "bg-warn"}`} />}
              label={`Sequence ${n}`}
              hint={r.status === "none" ? <span className="text-bad">{r.error}</span> : <>#{r.position} of {SOURCE_LABEL(r.source)}</>}
            >
              <span className="font-mono text-xs text-ink">{r.connection ? `${r.connection}:${r.model}` : "—"}</span>
            </Row>
          ))}
      </Group>
      {ORDER.map((p) => {
        const own = draft[p];
        const eff = data.effective[p];
        const inh = data.inherited[p];
        const ref = typeof own === "string" ? own : null;
        return (
          <Group
            key={p}
            id={`setting-models-${p}`}
            title={data.purposes[p] ?? p}
            actions={
              own !== undefined ? (
                <span className="flex items-center gap-1">
                  <Select
                    label={`${p}: chain or sequence`}
                    value={ref ?? ""}
                    onChange={(v) => change(p, v ? v : clean(eff?.entries ?? []))}
                    options={[{ value: "", label: "its own chain" }, ...usable.filter((n) => n !== p).map((n) => ({ value: n, label: `sequence ${n}` }))]}
                    className="w-40 [&>select]:w-full"
                  />
                  <button className="btn-ghost text-xs text-bad" onClick={() => change(p, null)}>{layer.kind === "settings" ? "Remove" : "Use the inherited chain"}</button>
                </span>
              ) : (
                <button className="btn-ghost text-xs" onClick={() => change(p, (p === "default" && inh?.source !== "legacy" ? clean(inh?.entries ?? []) : []))}>
                  <Plus size={13} /> Set a chain here
                </button>
              )
            }
            footer={p === "default" ? "Every purpose without its own chain uses this one." : p === "judge" ? "The judge has its own sequence: it uses this chain (or the named sequence chosen here), else the default chain." : undefined}
          >
            {ref !== null ? (
              <Row icon={<Tile icon={ListOrdered} color="bg-muted" />} label={`Uses the named sequence ${ref}`} hint={entriesText((data.sequences ?? []).find((x: any) => x.name === ref)?.entries ?? seqs[ref]?.entries ?? []) || "Defined below."} />
            ) : own ? (
              <ChainEditor own={own as Entry[]} conns={connOpts} first={list[0]?.name} change={(e) => change(p, e)} />
            ) : (
              <Row
                icon={<Tile icon={ListOrdered} color="bg-muted" />}
                label={eff?.entries?.length ? `In effect: from ${SOURCE_LABEL(eff.source)}${eff.sequence ? ` (sequence ${eff.sequence})` : ""}` : "No chain"}
                hint={entriesText(eff?.entries ?? []) || (p === "default" ? "Each purpose uses its own chain or the old settings." : "Uses the default chain.")}
              />
            )}
          </Group>
        );
      })}
      <Group
        id="setting-models-sequences"
        title="Named model sequences"
        footer="Named sequences merge by name: the most specific layer that mentions a name wins, so a study can override or disable one sequence and keep the others. The Assistant (with the model choice ability), tools and purposes above can use any sequence by name. Each entry's settings (the sliders button): thinking and effort where the model supports them, temperature, max output tokens, top p, top k, seed, stop sequences, penalties, context length, and any other parameter the provider takes. What the model takes is checked with litellm's model list or the Ollama server; settings it is known to refuse are left out of calls."
      >
        {seqNames
          .filter((n) => n !== "default" && n !== "judge")
          .map((n) => {
            const own = seqs[n];
            const eff = (data.sequences ?? []).find((x: any) => x.name === n);
            const inh = (data.inherited_sequences ?? []).find((x: any) => x.name === n);
            return (
              <div key={n} className="border-b border-line last:border-0" data-setting={`sequence-${n}`}>
                <div className="flex flex-wrap items-center gap-2 px-4 pt-3">
                  <span className="font-mono text-sm font-semibold text-ink">{n}</span>
                  <span className="text-xs text-muted">{own ? (own.disabled ? "disabled here" : "defined here") : eff ? `${eff.disabled ? "disabled in" : "from"} ${eff.source === "builtin" ? "the built-ins" : SOURCE_LABEL(eff.source)}` : ""}</span>
                  <span className="ml-auto flex items-center gap-1">
                    {own ? (
                      <button className="btn-ghost text-xs" onClick={() => changeSeq(n, null)}>{inh ? "Use the inherited one" : "Remove"}</button>
                    ) : (
                      <>
                        <button className="btn-ghost text-xs" onClick={() => changeSeq(n, { entries: clean(eff?.entries ?? []), description: eff?.description || undefined })}>Override here</button>
                        {!eff?.disabled && <button className="btn-ghost text-xs text-bad" onClick={() => changeSeq(n, { disabled: true })}>Disable here</button>}
                      </>
                    )}
                    {own && !own.disabled && inh && <button className="btn-ghost text-xs text-bad" onClick={() => changeSeq(n, { disabled: true })}>Disable here</button>}
                  </span>
                </div>
                {own && !own.disabled ? (
                  <>
                    <div className="px-4 pt-2">
                      <TextField label={`${n} description`} value={own.description ?? ""} onChange={(v) => changeSeq(n, { ...own, description: v || undefined })} className="w-full" placeholder="What this sequence is for" />
                    </div>
                    <ChainEditor own={own.entries ?? []} conns={connOpts} first={list[0]?.name} change={(e) => changeSeq(n, { ...own, entries: e })} />
                  </>
                ) : (
                  <Row label={own?.disabled || eff?.disabled ? "Not offered at this layer" : eff?.description || "Tried in order"} hint={own?.disabled ? "" : entriesText(eff?.entries ?? [])} />
                )}
              </div>
            );
          })}
        <div className="flex items-center gap-2 px-4 py-3">
          <TextField label="New sequence name" value={newName} onChange={setNewName} className="w-48" mono placeholder="new sequence name" />
          <button
            className="btn-ghost text-xs"
            disabled={!SEQ_NAME.test(newName) || seqNames.includes(newName) || ORDER.includes(newName)}
            onClick={() => {
              changeSeq(newName, { entries: [] });
              setNewName("");
            }}
          >
            <Plus size={13} /> Add a sequence
          </button>
        </div>
      </Group>
      <SaveBar dirty={dirty} save={save} discard={load} where={layer.label} />
    </>
  );
}
