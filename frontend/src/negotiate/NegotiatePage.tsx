import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronDown, ChevronUp, Handshake, LayoutGrid, Loader2, PanelBottom, PanelRight, PictureInPicture2, Pin, WifiOff } from "lucide-react";
import { api, ApiError } from "../api";
import { currentPath, navigate, queryParams } from "../router";
import { send, useStore, useUiState } from "../store";
import { ActionDock, ConfirmDialog } from "./ActionDock";
import { Assistant, FloatingPanels, StatusBoard, useAutoOpenAssistant } from "./Assistant";
import { Header } from "./Header";
import { SettingsDrawer } from "./SettingsDrawer";
import { Thread } from "./Thread";
import { MaximizedTool, ToolPane, ToolPopup } from "./ToolPane";
import { stopWebMCP, syncWebMCP } from "../webmcp";
import { useDevice, type Device } from "../device";
import * as telemetry from "../telemetry";
import { Splitter, useLayoutSize } from "../ui/Splitter";
import { PinnedMessages } from "./Notifications";
import { Persona, assistantPlace, assistantStyle, useAssistantInTools, useAssistantSlot } from "./Persona";
import { CustomStyle } from "./CustomStyle";
import { AssistantIcon, useLookColors } from "./look";

function useMedia(q: string) {
  const [d, setD] = useState(() => window.matchMedia(q).matches);
  useEffect(() => {
    const m = window.matchMedia(q);
    const on = () => setD(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, [q]);
  return d;
}


/** History on top; below it the action dock, with the offer generators (the
 *  side pane) next to it when `withSide` is set (the full view). Dividers
 *  resize the dock against the history and the generators against the dock. */
function Center({ withSide = false, dockMax, prefix = "" }: { withSide?: boolean; dockMax?: string; prefix?: string }) {
  const centerRef = useRef<HTMLDivElement>(null);
  const dockRef = useRef<HTMLDivElement>(null);
  const rowRef = useRef<HTMLDivElement>(null);
  const sideRef = useRef<HTMLDivElement>(null);
  const [dock, setDock, commitDock] = useLayoutSize(`${prefix}dock`);
  const [side, setSide, commitSide] = useLayoutSize("side");
  const share = (el: HTMLElement | null, of: HTMLElement | null, h: boolean) =>
    el && of ? (h ? el.offsetHeight / Math.max(1, of.offsetHeight) : el.offsetWidth / Math.max(1, of.offsetWidth)) : 0.4;
  const assistantError = useStore((s) => s.state?.assistant_error);
  const modelError = useStore((s) => s.state?.model_error);
  return (
    <div ref={centerRef} className="flex min-h-0 min-w-0 flex-1 flex-col bg-paper">
      {assistantError && (
        <div role="alert" className="mx-3 mt-3 shrink-0 rounded-lg bg-bad/10 px-3 py-2 text-sm text-bad">
          The Assistant could not be started, so this session runs without it. {assistantError}
        </div>
      )}
      {modelError && !assistantError && (
        <div role="alert" className="mx-3 mt-3 shrink-0 rounded-lg bg-bad/10 px-3 py-2 text-sm text-bad">
          {modelError}
        </div>
      )}
      <FloatingPanels />
      <Thread />
      <Splitter
        dir="row"
        after
        container={centerRef}
        value={dock}
        fallback={() => share(dockRef.current, centerRef.current, true)}
        onChange={setDock}
        onCommit={commitDock}
        min={0.2}
        max={0.88}
        label="Resize the offer area"
      />
      <div ref={dockRef} data-region="dock" className="flex min-h-0 shrink-0 flex-col" style={dock !== undefined ? { height: `${dock * 100}%` } : undefined}>
        {withSide ? (
          <div ref={rowRef} className={`flex min-h-0 flex-1 ${dock === undefined ? "max-h-[64vh] min-h-[340px]" : ""}`}>
            <ActionDock embedded />
            <Splitter
              dir="col"
              after
              container={rowRef}
              value={side}
              fallback={() => share(sideRef.current, rowRef.current, false)}
              onChange={setSide}
              onCommit={commitSide}
              min={0.2}
              max={0.65}
              label="Resize the offer generators"
            />
            <div
              ref={sideRef}
              className={`flex min-h-0 min-w-[240px] flex-col bg-surface ${side === undefined ? "w-[340px] shrink-0 xl:w-[400px]" : "shrink"}`}
              style={side !== undefined ? { width: `${side * 100}%` } : undefined}
            >
              <ToolPane panes={["side"]} className="min-h-0 flex-1" label="Offer generators" />
            </div>
          </div>
        ) : dock === undefined ? (
          <ActionDock maxHeight={dockMax} launcher />
        ) : (
          <ActionDock embedded launcher />
        )}
      </div>
    </div>
  );
}

/** A column of upper / lower tool panes with a divider between them. */
function ToolColumn() {
  const st = useStore((s) => s.state)!;
  const ref = useRef<HTMLDivElement>(null);
  const upperRef = useRef<HTMLDivElement>(null);
  const [upper, setUpper, commitUpper] = useLayoutSize("upper");
  const has = (p: string) => st.tools.some((t) => t.pane === p);
  const u = upper ?? 0.5;
  if (!(has("upper") && has("lower")))
    return <ToolPane panes={[has("upper") ? "upper" : "lower"]} className="min-h-0 flex-1" label="Tools" />;
  return (
    <div ref={ref} className="flex min-h-0 flex-1 flex-col">
      <div ref={upperRef} className="flex min-h-0 flex-col" style={{ flex: `${u} 1 0%` }}>
        <ToolPane panes={["upper"]} className="min-h-0 flex-1" label="Upper tools" />
      </div>
      <Splitter
        dir="row"
        container={ref}
        value={upper}
        fallback={() => 0.5}
        onChange={setUpper}
        onCommit={commitUpper}
        min={0.12}
        max={0.88}
        label="Resize the upper and lower tools"
      />
      <div className="flex min-h-0 flex-col" style={{ flex: `${1 - u} 1 0%` }}>
        <ToolPane panes={["lower"]} className="min-h-0 flex-1" label="Lower tools" />
      </div>
    </div>
  );
}

/** The tools column's default share of the width on a tablet in landscape, and in the
 *  desktop's simple view (the same proportions, so two columns fit side by side). */
const SIMPLE_TOOLS = 0.42;

function Desktop() {
  const st = useStore((s) => s.state)!;
  // an open tool popup is the tool in front: with place = tools the Assistant takes its window
  const inPopup = useAssistantSlot((s) => s.inPopup);
  const open = useStore((s) => s.assistantOpen) && !!st.support && !inPopup;
  const setAssistant = useStore((s) => s.setAssistantOpen);
  const wide = useMedia("(min-width: 1600px)");
  const rowRef = useRef<HTMLDivElement>(null);
  const [tools, setTools, commitTools] = useLayoutSize("tools");
  // the simple view's tool column has its own size: wider by default (a tablet's
  // proportions), so a pinned tool has room for two columns side by side
  const [simpleW, setSimpleW, commitSimpleW] = useLayoutSize("simple_tools");
  const [asst, setAsst, commitAsst] = useLayoutSize("assistant");
  const view = st.layout.view;
  const collapsed = st.layout.collapsed ?? [];
  const share = Math.max(0.15, Math.min(0.7, tools ?? 0.36));
  const has = (p: string) => st.tools.some((t) => t.pane === p);
  const toolsCol = view === "full" && !collapsed.includes("tools") && (has("upper") || has("lower"));
  const sideCol = view === "full" && !collapsed.includes("side") && has("side");
  const simpleCol = view === "simple" && !collapsed.includes("tools");
  // presentation.place = tools: the open Assistant takes the tool area's place (the tools stay
  // mounted underneath and come back when it closes); with no tool area it opens beside the page
  const overTools = open && assistantPlace(st) === "tools" && (toolsCol || simpleCol);
  const assistantOpen = open && !overTools && assistantStyle(st, "desktop") !== "persona";
  useAssistantInTools(overTools);
  useReveal(() => overTools && setAssistant(false));
  useUncoverForHighlights(overTools, () => setAssistant(false));
  const toolsSplitter = (after: boolean) => (
    <Splitter
      dir="col"
      after={after}
      container={rowRef}
      value={tools}
      fallback={() => share}
      onChange={setTools}
      onCommit={commitTools}
      min={0.15}
      max={0.7}
      label="Resize the tools"
    />
  );
  // the simple view's one tool column: right of the negotiation, or left (interface.simple_tools_side)
  const simpleLeft = st.layout.tools_side === "left";
  const simpleShare = Math.max(0.25, Math.min(0.65, simpleW ?? SIMPLE_TOOLS));
  const simpleSplitter = (after: boolean) => (
    <Splitter
      dir="col"
      after={after}
      container={rowRef}
      value={simpleW}
      fallback={() => simpleShare}
      onChange={setSimpleW}
      onCommit={commitSimpleW}
      min={0.25}
      max={0.65}
      label="Resize the tools"
    />
  );
  const simpleTools = (
    <div data-region="tools" data-side={simpleLeft ? "left" : "right"} className="flex min-h-0 flex-col bg-surface" style={{ width: `${simpleShare * 100}%`, minWidth: 280 }}>
      {overTools && <Assistant fill />}
      <ToolPane panes={["upper", "lower", "side"]} className={`flex-1 ${overTools ? "hidden" : ""}`} label="Tools" />
    </div>
  );
  return (
    <div ref={rowRef} className="flex min-h-0 flex-1">
      {toolsCol && (
        <>
          <div data-region="tools" className="flex min-h-0 flex-col bg-surface" style={{ width: `${share * 100}%`, minWidth: 240 }}>
            {overTools && <Assistant fill />}
            <div className={`min-h-0 flex-1 flex-col ${overTools ? "hidden" : "flex"}`}>
              <ToolColumn />
            </div>
          </div>
          {toolsSplitter(false)}
        </>
      )}
      {simpleCol && simpleLeft && (
        <>
          {simpleTools}
          {simpleSplitter(false)}
        </>
      )}
      <Center withSide={sideCol} />
      {simpleCol && !simpleLeft && (
        <>
          {simpleSplitter(true)}
          {simpleTools}
        </>
      )}
      {assistantOpen &&
        (wide ? (
          <>
            <Splitter
              dir="col"
              after
              container={rowRef}
              value={asst}
              fallback={() => 360 / Math.max(1, rowRef.current?.offsetWidth ?? 1600)}
              onChange={setAsst}
              onCommit={commitAsst}
              min={0.15}
              max={0.45}
              label="Resize the assistant"
            />
            <div className="flex min-h-0 shrink-0" style={{ width: asst !== undefined ? `${asst * 100}%` : 360 }}>
              <Assistant fill />
            </div>
          </>
        ) : (
          <div className="absolute bottom-0 right-0 top-14 z-40 flex shadow-pop">
            <Assistant />
          </div>
        ))}
    </div>
  );
}

/** The assistant as a slide-over panel (tablets, narrow desktops); `hidden` when it sits in
 *  the tool area instead. */
function AssistantOverlay({ hidden = false }: { hidden?: boolean }) {
  const inPopup = useAssistantSlot((s) => s.inPopup);
  const open = useStore((s) => s.assistantOpen) && !inPopup;
  const persona = useStore((s) => assistantStyle(s.state, "tablet") === "persona");
  if (!open || persona || hidden) return null;
  return (
    <div className="absolute bottom-0 right-0 top-14 z-40 flex w-full max-w-[420px] shadow-pop">
      <Assistant />
    </div>
  );
}

/** While the Assistant covers the tool area: a new highlight on something in a tool (the
 *  Assistant pointing at it) closes the conversation so the tool can be seen. */
function useUncoverForHighlights(overTools: boolean, close: () => void) {
  const ids = useStore((s) => (s.state?.highlights ?? []).map((h) => `${h.id}:${h.target}`).join("|"));
  const seen = useRef(ids);
  useEffect(() => {
    const before = new Set(seen.current.split("|"));
    seen.current = ids;
    if (!overTools || !ids) return;
    const fresh = ids.split("|").filter((x) => !before.has(x)).map((x) => x.slice(x.indexOf(":") + 1).toLowerCase());
    if (!fresh.length) return;
    const inTools = [...document.querySelectorAll<HTMLElement>("[data-region=tools] [data-anchor]")].some((el) =>
      fresh.includes((el.dataset.anchor ?? "").toLowerCase()));
    if (inTools) close();
  }, [ids, overTools]);
}

/** Re-runs `fn` whenever the server asks to reveal a tool (e.g. the
 *  participant's own preferences when a negotiation starts). */
function useReveal(fn: () => void) {
  const seq = useStore((s) => s.state?.reveal?.seq);
  const seen = useRef(seq);
  useEffect(() => {
    if (seq !== undefined && seq !== seen.current) {
      seen.current = seq;
      fn();
    }
  }, [seq]);
}

/** Tablets. Landscape: the negotiation plus one tools column. Portrait: the
 *  negotiation with a tool tray along the bottom that expands on demand. */
function Tablet({ landscape }: { landscape: boolean }) {
  const st = useStore((s) => s.state)!;
  const [trayOpen, setTrayOpen] = useUiState("tablet.tray", false);
  const rowRef = useRef<HTMLDivElement>(null);
  const colRef = useRef<HTMLDivElement>(null);
  const [tools, setTools, commitTools] = useLayoutSize("tablet_tools");
  const [tray, setTray, commitTray] = useLayoutSize("tray");
  const focus = st.layout.view === "focus" || st.layout.view === "bare";
  const hasTools = st.tools.some((t) => t.visible);
  const inPopup = useAssistantSlot((s) => s.inPopup);
  const open = useStore((s) => s.assistantOpen) && !!st.support && !inPopup;
  const setAssistant = useStore((s) => s.setAssistantOpen);
  // presentation.place = tools: the open Assistant fills the tools column (landscape) or the
  // open tray (portrait); otherwise it slides over the right edge
  const overTools = open && assistantPlace(st) === "tools" && !focus && hasTools && (landscape || trayOpen);
  useAssistantInTools(overTools);
  useReveal(() => {
    setTrayOpen(true);
    if (assistantPlace(st) === "tools") setAssistant(false);
  });
  useUncoverForHighlights(overTools, () => setAssistant(false));
  if (landscape) {
    const w = tools ?? SIMPLE_TOOLS;
    return (
      <div ref={rowRef} className="flex min-h-0 flex-1">
        <Center prefix="tablet_" />
        {!focus && hasTools && (
          <>
            <Splitter dir="col" after container={rowRef} value={tools} fallback={() => w} onChange={setTools} onCommit={commitTools} min={0.25} max={0.65} label="Resize the tools" />
            <div data-region="tools" className="flex min-h-0 flex-col bg-surface" style={{ width: `${w * 100}%`, minWidth: 280 }}>
              {overTools && <Assistant fill />}
              <ToolPane panes={["side", "upper", "lower"]} className={`min-h-0 flex-1 ${overTools ? "hidden" : ""}`} label="Tools" />
            </div>
          </>
        )}
        <AssistantOverlay hidden={overTools} />
      </div>
    );
  }
  const h = tray ?? 0.42;
  return (
    <div ref={colRef} className="flex min-h-0 flex-1 flex-col">
      <Center prefix="tablet_" dockMax={trayOpen ? "max-h-[30vh]" : "max-h-[58vh]"} />
      {!focus && hasTools && (
        <>
          {trayOpen && (
            <Splitter dir="row" after container={colRef} value={tray} fallback={() => h} onChange={setTray} onCommit={commitTray} min={0.2} max={0.8} label="Resize the tools" />
          )}
          <div data-region="tools" className={`flex shrink-0 flex-col bg-surface ${trayOpen ? "" : "border-t border-line"}`} style={trayOpen ? { height: `${h * 100}%` } : undefined}>
            <button className="flex items-center justify-between px-4 py-2.5 text-sm font-medium" onClick={() => setTrayOpen(!trayOpen)} aria-expanded={trayOpen}>
              <span className="flex items-center gap-2">
                <LayoutGrid size={16} /> Tools
              </span>
              {trayOpen ? <ChevronDown size={18} /> : <ChevronUp size={18} />}
            </button>
            {overTools && (
              <div className="flex min-h-0 flex-1">
                <Assistant fill />
              </div>
            )}
            {trayOpen && <ToolPane panes={["side", "upper", "lower"]} className={`min-h-0 flex-1 ${overTools ? "hidden" : ""}`} label="Tools" />}
          </div>
        </>
      )}
      <AssistantOverlay hidden={overTools} />
    </div>
  );
}

function Mobile() {
  const st = useStore((s) => s.state)!;
  const assistantOpen = useStore((s) => s.assistantOpen);
  const setAssistant = useStore((s) => s.setAssistantOpen);
  const [tab, setTab] = useUiState<"negotiate" | "tools">("mobile.tab", "negotiate");
  // the bare view has no tools at all; focus hides them too (a revealed tool brings them back)
  const noTools = st.layout.view === "bare" || st.layout.view === "focus";
  useReveal(() => {
    if (st.layout.view === "bare") return;
    setAssistant(false);
    setTab("tools");
  });
  const current = assistantOpen ? "assistant" : noTools && tab === "tools" ? "negotiate" : tab;
  const sections: any[] = [
    ["negotiate", Handshake, "Negotiate"],
    ...(noTools ? [] : [["tools", LayoutGrid, "Tools"]]),
    ...(st.support ? [["assistant", AssistantIcon, "Assistant"]] : []),
  ];
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex min-h-0 flex-1">
        {current === "negotiate" && <Center />}
        {current === "tools" && (
          <div data-region="tools" className="flex min-w-0 flex-1">
            <ToolPane panes={["upper", "lower", "side"]} className="min-w-0 flex-1 bg-surface" label="Tools" />
          </div>
        )}
        {current === "assistant" && <Assistant />}
      </div>
      {sections.length > 1 && (
      <nav className={`grid shrink-0 border-t border-line bg-surface ${sections.length === 3 ? "grid-cols-3" : "grid-cols-2"}`} aria-label="Sections">
        {sections.map(([k, I, l]: any) => (
          <button
            key={k}
            aria-current={current === k}
            className={`flex flex-col items-center gap-0.5 py-2 text-[11px] ${current === k ? "text-you" : "text-muted"}`}
            onClick={() => {
              if (k === "assistant") setAssistant(true);
              else {
                setAssistant(false);
                setTab(k);
              }
            }}
          >
            <I size={18} /> {l}
          </button>
        ))}
      </nav>
      )}
    </div>
  );
}

/** Where the Advisor's chat sits on wide screens: under the scenario information, full height in
 *  its own column beside it, or popped out in a floating window (``popped``; pinning it back returns
 *  it to where it was). Kept in this browser across reloads. */
type AdvisorPlace = "below" | "side";
const ADVISOR_PLACE_KEY = "hani.advisor.place";
const ADVISOR_WINDOW_KEY = "hani.advisor.window";

function readJson<T>(key: string, fallback: T): T {
  try {
    const v = JSON.parse(localStorage.getItem(key) || "null");
    return v ?? fallback;
  } catch {
    return fallback;
  }
}

function writeJson(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* private window */
  }
}

function useAdvisorPlace(): [{ place: AdvisorPlace; popped: boolean }, (v: { place: AdvisorPlace; popped: boolean }) => void] {
  const [v, setV] = useUiState("advisor.place", readJson(ADVISOR_PLACE_KEY, { place: "below" as AdvisorPlace, popped: false }));
  const set = (next: { place: AdvisorPlace; popped: boolean }) => {
    setV(next);
    writeJson(ADVISOR_PLACE_KEY, next);
    send({ type: "event", name: "advisor_moved", component: "assistant", value: next });
  };
  const place: AdvisorPlace = v?.place === "side" ? "side" : "below";
  return [{ place, popped: !!v?.popped }, set];
}

/** The buttons in the Advisor's header that move it. */
function AdvisorPlaceButtons({ place, popped, set }: { place: AdvisorPlace; popped: boolean; set: (v: { place: AdvisorPlace; popped: boolean }) => void }) {
  const btn = "btn-ghost px-1.5";
  if (popped) {
    return (
      <button className={btn} aria-label="Pin back" title={place === "side" ? "Pin back, full height" : "Pin back under the scenario information"} onClick={() => set({ place, popped: false })}>
        <Pin size={16} />
      </button>
    );
  }
  return (
    <>
      {place === "below" ? (
        <button className={btn} aria-label="Full height" title="Full height, beside the scenario information" onClick={() => set({ place: "side", popped: false })}>
          <PanelRight size={16} />
        </button>
      ) : (
        <button className={btn} aria-label="Under the scenario information" title="Under the scenario information" onClick={() => set({ place: "below", popped: false })}>
          <PanelBottom size={16} />
        </button>
      )}
      <button className={btn} aria-label="Pop out" title="Pop out in a window" onClick={() => set({ place, popped: true })}>
        <PictureInPicture2 size={16} />
      </button>
    </>
  );
}

/** The popped-out Advisor: a floating, non-blocking window (drag it by its header, resize it from
 *  its corner; it remembers where it was). */
function AdvisorWindow({ actions }: { actions: React.ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ x: number; y: number; w: number; h: number } | null>(() => readJson(ADVISOR_WINDOW_KEY, null));
  const drag = useRef<{ dx: number; dy: number } | null>(null);
  const clamp = (x: number, y: number) => {
    const w = box.current?.offsetWidth ?? 380;
    return { x: Math.max(8 - w + 120, Math.min(window.innerWidth - 120, x)), y: Math.max(8, Math.min(window.innerHeight - 48, y)) };
  };
  const save = () => {
    const el = box.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const p = { x: r.left, y: r.top, w: r.width, h: r.height };
    setPos(p);
    writeJson(ADVISOR_WINDOW_KEY, p);
  };
  const style: React.CSSProperties = pos
    ? { left: clamp(pos.x, pos.y).x, top: clamp(pos.x, pos.y).y, width: pos.w, height: pos.h }
    : { right: 16, bottom: 16 };
  return createPortal(
    <div
      ref={box}
      role="dialog"
      aria-modal={false}
      aria-label="Advisor (window)"
      data-testid="advisor-window"
      onPointerUp={save}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d || !box.current) return;
        const p = clamp(e.clientX - d.dx, e.clientY - d.dy);
        Object.assign(box.current.style, { left: `${p.x}px`, top: `${p.y}px`, right: "auto", bottom: "auto" });
      }}
      className="enter fixed z-[55] flex h-[min(560px,calc(100dvh-6rem))] max-h-[calc(100dvh-1rem)] min-h-[240px] w-[380px] min-w-[300px] max-w-[calc(100vw-1rem)] resize flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-pop"
      style={style}
    >
      <Assistant
        fill
        pinned
        actions={actions}
        onTitlePointerDown={(e) => {
          const r = box.current!.getBoundingClientRect();
          drag.current = { dx: e.clientX - r.left, dy: e.clientY - r.top };
          (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
          const up = () => {
            drag.current = null;
            window.removeEventListener("pointerup", up);
          };
          window.addEventListener("pointerup", up);
        }}
      />
    </div>,
    document.body,
  );
}

/** The Advisor's fixed screen (assistant_type: advisor). Wide screens: the history with the offer
 *  area under it on the left; on the right the scenario information (Preferences, Scenario Info,
 *  My Results) above the Advisor's chat, which is always open. Narrow screens: three tabs. Nothing
 *  can be rearranged; the dividers only resize. */
function AdvisorScreen({ columns }: { columns: boolean }) {
  const st = useStore((s) => s.state)!;
  const rowRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const colRef = useRef<HTMLDivElement>(null);
  const [side, setSide, commitSide] = useLayoutSize("advisor_side");
  const [info, setInfo, commitInfo] = useLayoutSize("advisor_info");
  const [chatW, setChatW, commitChatW] = useLayoutSize("advisor_chat");
  const [where, setWhere] = useAdvisorPlace();
  const [tab, setTab] = useUiState<"negotiate" | "info" | "assistant">("advisor.tab", "negotiate");
  const asking = !!st.pending_question;
  const hasInfo = st.tools.some((t) => t.visible);
  const hasChat = !!st.support;
  useReveal(() => !columns && setTab("info"));
  useEffect(() => {
    if (asking && !columns) setTab("assistant"); // a question brings the chat to the front
  }, [asking, columns]);
  if (!columns) {
    const sections: any[] = [
      ["negotiate", Handshake, "Negotiate"],
      ...(hasInfo ? [["info", LayoutGrid, "Scenario"]] : []),
      ...(hasChat ? [["assistant", AssistantIcon, st.support!.name || "Advisor"]] : []),
    ];
    const current = sections.some(([k]) => k === tab) ? tab : "negotiate";
    return (
      <div className="flex min-h-0 flex-1 flex-col" data-advisor-screen="tabs">
        <div className="flex min-h-0 flex-1">
          {current === "negotiate" && <Center />}
          {current === "info" && (
            <div data-region="tools" className="flex min-w-0 flex-1">
              <ToolPane panes={["upper", "lower", "side"]} className="min-w-0 flex-1 bg-surface" label="Scenario information" />
            </div>
          )}
          {current === "assistant" && <Assistant fill pinned />}
        </div>
        {sections.length > 1 && (
          <nav className={`grid shrink-0 border-t border-line bg-surface ${sections.length === 3 ? "grid-cols-3" : "grid-cols-2"}`} aria-label="Sections">
            {sections.map(([k, I, l]: any) => (
              <button key={k} aria-current={current === k} className={`flex flex-col items-center gap-0.5 py-2 text-[11px] ${current === k ? "text-you" : "text-muted"}`} onClick={() => setTab(k)}>
                <I size={18} /> {l}
              </button>
            ))}
          </nav>
        )}
      </div>
    );
  }
  const w = Math.max(0.28, Math.min(0.55, side ?? 0.38));
  const u = info ?? 0.45;
  const buttons = <AdvisorPlaceButtons place={where.place} popped={where.popped} set={setWhere} />;
  // the chat in the side column under the information, in its own full-height column, or in a window
  const below = hasChat && !where.popped && (where.place === "below" || !hasInfo);
  const fullHeight = hasChat && hasInfo && !where.popped && where.place === "side";
  const c = Math.max(0.2, Math.min(0.45, chatW ?? 0.3));
  return (
    <div ref={rowRef} className="flex min-h-0 flex-1" data-advisor-screen="columns" data-advisor-place={where.popped ? "window" : below ? "below" : "side"}>
      <div ref={innerRef} className="flex min-h-0 min-w-0 flex-1">
      <Center />
      {(hasInfo || below) && (
        <>
          <Splitter dir="col" after container={innerRef} value={side} fallback={() => w} onChange={setSide} onCommit={commitSide} min={0.28} max={0.55} label="Resize the side column" />
          <div ref={colRef} className="flex min-h-0 flex-col bg-surface" style={{ width: `${w * 100}%`, minWidth: 320 }}>
            {hasInfo && (
              <div data-region="tools" className="flex min-h-0 flex-col" style={below ? { flex: `${u} 1 0%` } : { flex: "1 1 0%" }}>
                <ToolPane panes={["upper", "lower", "side"]} className="min-h-0 flex-1" label="Scenario information" />
              </div>
            )}
            {hasInfo && below && (
              <Splitter dir="row" container={colRef} value={info} fallback={() => 0.45} onChange={setInfo} onCommit={commitInfo} min={0.15} max={0.8} label="Resize the scenario information and the chat" />
            )}
            {below && (
              <div className="flex min-h-0 flex-col border-t border-line" style={{ flex: hasInfo ? `${1 - u} 1 0%` : "1 1 0%" }}>
                <Assistant fill pinned actions={buttons} />
              </div>
            )}
          </div>
        </>
      )}
      </div>
      {fullHeight && (
            <>
              <Splitter dir="col" after container={rowRef} value={chatW} fallback={() => c} onChange={setChatW} onCommit={commitChatW} min={0.2} max={0.45} label="Resize the chat" />
              <div className="flex min-h-0 flex-col border-l border-line bg-surface" style={{ width: `${c * 100}%`, minWidth: 300 }}>
                <Assistant fill pinned actions={buttons} />
              </div>
        </>
      )}
      {hasChat && where.popped && <AdvisorWindow actions={buttons} />}
    </div>
  );
}

/** The negotiation screen itself (no networking): shared by the live page and the replay frame. */
export function NegotiateBody({ device, landscape, live = true }: { device: Device; landscape: boolean; live?: boolean }) {
  const connected = useStore((s) => s.connected);
  const [settings, setSettings] = useUiState("settingsDrawer", false);
  const advisor = useStore((s) => s.state?.assistant_type === "advisor");
  return (
    <div className="relative flex h-[100dvh] flex-col">
      <Header onSettings={() => setSettings(true)} device={device} />
      {live && !connected && (
        <div className="flex items-center justify-center gap-2 bg-warn/15 px-3 py-1 text-xs text-warn" role="status">
          <WifiOff size={13} /> Reconnecting…
        </div>
      )}
      <PinnedMessages position="top" live={live} />
      {advisor ? <AdvisorScreen columns={device === "desktop" || (device === "tablet" && landscape)} />
        : device === "desktop" ? <Desktop /> : device === "tablet" ? <Tablet landscape={landscape} /> : <Mobile />}
      <PinnedMessages position="bottom" live={live} />
      <StatusBoard />
      <Persona device={device} live={live} />
      <MaximizedTool />
      <ToolPopup />
      <ConfirmDialog />
      <CustomStyle />
      <SettingsDrawer open={settings} onClose={() => setSettings(false)} />
    </div>
  );
}

export function NegotiatePage({ mode }: { mode: "main" | "guest" }) {
  const st = useStore((s) => s.state);
  const connected = useStore((s) => s.connected);
  const connect = useStore((s) => s.connect);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0); // bumped by "Try again"
  const { device, landscape } = useDevice();
  useLookColors();
  useAutoOpenAssistant();

  useEffect(() => {
    telemetry.start();
    return () => telemetry.stop();
  }, []);
  useEffect(() => {
    telemetry.setDevice(device, landscape);
  }, [device, landscape]);

  useEffect(() => {
    let alive = true;
    const start = () =>
      api<{ sid: string }>("/api/session", { body: { mode, query: queryParams() } })
        .then(({ sid }) => alive && connect(sid))
        .catch((e: ApiError) => {
          if (!alive) return;
          if (e.status === 401) navigate(`/login?next=${encodeURIComponent(currentPath() + location.search)}`, true);
          else if (e.status === 403 && e.message === "consent_required")
            navigate(`/consent?next=${encodeURIComponent(currentPath() + location.search)}`, true); // keep ?group=
          else setError(e.message);
        });
    start();
    const lost = () => start();
    window.addEventListener("hani-session-lost", lost);
    return () => {
      alive = false;
      window.removeEventListener("hani-session-lost", lost);
      useStore.getState().disconnect();
    };
  }, [mode, connect, attempt]);

  const webmcp = st?.webmcp;
  useEffect(() => {
    syncWebMCP(webmcp);
  }, [webmcp?.enabled, webmcp?.actions]);
  useEffect(() => () => stopWebMCP(), []);

  useEffect(() => {
    if (connected) useStore.getState().send({ type: "device", device, landscape });
  }, [connected, device, landscape]);

  // once per page view, not again on every reconnect
  const viewed = useRef<string | null>(null);
  useEffect(() => {
    if (connected && viewed.current !== mode && useStore.getState().send({ type: "event", name: "page_view", component: mode, value: { path: currentPath(), width: window.innerWidth } }))
      viewed.current = mode;
  }, [connected, mode]);

  useEffect(() => {
    if (st?.scenario?.title) document.title = `${st.scenario.title} · ${document.documentElement.dataset.brand || "HANI2"}`;
  }, [st?.scenario?.title]);

  if (error)
    return (
      <div className="flex h-screen items-center justify-center p-6 text-center">
        <div>
          <div className="mb-2 text-lg font-semibold">This page could not be opened</div>
          <p className="text-sm text-muted">{error}</p>
          <button className="btn-primary mt-4" onClick={() => (setError(null), setAttempt((a) => a + 1))}>
            Try again
          </button>
        </div>
      </div>
    );
  if (!st)
    return (
      <div className="flex h-screen items-center justify-center gap-2 text-sm text-muted">
        <Loader2 size={18} className="animate-spin" /> Preparing your negotiation…
      </div>
    );
  return <NegotiateBody device={device} landscape={landscape} />;
}
