import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import clsx from "clsx";
import {
  Activity,
  ArrowUpRight,
  Brain,
  CheckCircle2,
  Code2,
  Copy,
  ExternalLink,
  Filter,
  GitBranch,
  Globe,
  Loader2,
  Maximize2,
  MessageCircle,
  Minimize2,
  OctagonX,
  Phone,
  Play,
  Radio,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { DashboardLayout } from "../../components/Dashboard";
import { RoomPhoto } from "../../components/ListingCard";
import { Badge, Button, Spinner, useToast } from "../../components/ui";
import { api, getToken } from "../../lib/api";
import { fullVnd, num, shortVnd, timeAgo } from "../../lib/format";

type ArchNodeMeta = {
  id: string;
  step?: string;
  title: string;
  subtitle: string;
  module?: string;
  category: "collect" | "filter" | "ml" | "llm" | "rule" | "gate" | "output" | "warning" | "blocked";
  x?: number;
  y?: number;
};

type ArchEdgeMeta = {
  id: string;
  source: string;
  target: string;
  label: string;
};

type TraceStep = {
  node_id: string;
  status: "idle" | "running" | "passed" | "branched" | "warning" | "blocked";
  latency_ms?: number;
  summary?: string;
  highlights?: string[];
  detail?: Record<string, unknown>;
};

type PostPreview = {
  source_name: string;
  url: string;
  title_hint: string;
  raw_text: string;
  images: string[];
};

type ExtractedVisual = {
  title?: string;
  price?: number;
  area?: number | null;
  district?: string;
  street?: string | null;
  address?: string;
  room_type?: string;
  room_type_label?: string;
  amenities?: string[];
  amenity_labels?: string[];
  contact_phone?: string | null;
  phone_formatted?: string | null;
  contact_name?: string | null;
  has_zalo?: boolean;
  zalo_status?: string;
  engine?: string;
  ai_mid_price?: number;
  ai_low_price?: number;
  ai_high_price?: number;
  monthly_total?: number;
  risk_score?: number;
  risk_level?: "low" | "medium" | "high";
  risk_reasons?: string[];
  quality_score?: number;
  reason?: string;
  llm_raw?: Record<string, unknown> | null;
};

type LiveTrace = {
  trace_id: string;
  started_at: string;
  total_ms: number;
  final_outcome: string;
  listing_id: number | null;
  preview: PostPreview;
  extracted_visual: ExtractedVisual;
  active_edges?: string[];
  steps: TraceStep[];
};

type LiveSystemState = {
  services: { elasticsearch: boolean; llm?: boolean; llm_model: string; active_label?: string; queue: string };
  stats_24h: {
    collected: number;
    valid: number;
    merged: number;
    filtered: number;
    active_listings: number;
    moderation_queue: number;
    high_risk_hidden?: number;
  };
  crawlable_sources: { id: number; name: string; source_group: string; active_listings: number }[];
  nodes: ArchNodeMeta[];
  edges: ArchEdgeMeta[];
  recent_traces: LiveTrace[];
};

type FlowNodeData = ArchNodeMeta & {
  liveStatus: TraceStep["status"];
  latencyMs?: number;
  liveSummary?: string;
  highlights?: string[];
  selectedNode?: boolean;
};

const CATEGORY_STYLE: Record<
  ArchNodeMeta["category"],
  { icon: LucideIcon; accent: string; badgeBg: string; borderActive: string }
> = {
  collect: { icon: Globe, accent: "text-sky-400", badgeBg: "bg-sky-500/15 text-sky-300 border-sky-500/30", borderActive: "border-sky-400 shadow-[0_0_24px_rgba(56,189,248,0.28)]" },
  filter: { icon: Filter, accent: "text-indigo-400", badgeBg: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30", borderActive: "border-indigo-400 shadow-[0_0_24px_rgba(129,140,248,0.28)]" },
  ml: { icon: Brain, accent: "text-fuchsia-400", badgeBg: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30", borderActive: "border-fuchsia-400 shadow-[0_0_24px_rgba(232,121,249,0.28)]" },
  llm: { icon: Sparkles, accent: "text-amber-300", badgeBg: "bg-amber-500/20 text-amber-200 border-amber-400/40", borderActive: "border-amber-400 shadow-[0_0_30px_rgba(251,191,36,0.35)]" },
  rule: { icon: ShieldCheck, accent: "text-teal-300", badgeBg: "bg-teal-500/15 text-teal-200 border-teal-500/30", borderActive: "border-teal-400 shadow-[0_0_24px_rgba(45,212,191,0.28)]" },
  gate: { icon: GitBranch, accent: "text-blue-400", badgeBg: "bg-blue-500/15 text-blue-200 border-blue-500/30", borderActive: "border-blue-400 shadow-[0_0_24px_rgba(96,165,250,0.28)]" },
  output: { icon: CheckCircle2, accent: "text-emerald-400", badgeBg: "bg-emerald-500/15 text-emerald-200 border-emerald-500/35", borderActive: "border-emerald-400 shadow-[0_0_28px_rgba(52,211,153,0.32)]" },
  warning: { icon: ShieldAlert, accent: "text-orange-400", badgeBg: "bg-orange-500/15 text-orange-200 border-orange-500/35", borderActive: "border-orange-400 shadow-[0_0_26px_rgba(251,146,60,0.32)]" },
  blocked: { icon: OctagonX, accent: "text-rose-400", badgeBg: "bg-rose-500/15 text-rose-200 border-rose-500/35", borderActive: "border-rose-500 shadow-[0_0_26px_rgba(244,63,94,0.32)]" },
};

const DEFAULT_POSITIONS: Record<string, { x: number; y: number }> = {
  crawler: { x: 20, y: 170 },
  preprocess: { x: 295, y: 170 },
  ml_gate: { x: 570, y: 170 },
  blocked_early: { x: 570, y: 390 },
  muse_llm: { x: 855, y: 70 },
  rule_verify: { x: 1145, y: 70 },
  dedupe: { x: 1145, y: 290 },
  pricing_ai: { x: 1435, y: 70 },
  risk_engine: { x: 1435, y: 290 },
  moderation_gate: { x: 1725, y: 180 },
  published_web: { x: 2010, y: 70 },
  moderation_queue: { x: 2010, y: 295 },
};

function ArchitectureNodeCard({ data }: NodeProps<Node<FlowNodeData>>) {
  const cfg = CATEGORY_STYLE[data.category] ?? CATEGORY_STYLE.rule;
  const Icon = cfg.icon;
  const st = data.liveStatus;

  const statusPill =
    st === "running" ? (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-400/20 px-2 py-0.5 text-[10px] font-bold text-amber-200">
        <Loader2 className="h-3 w-3 animate-spin" /> Đang xử lý
      </span>
    ) : st === "passed" ? (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 px-2 py-0.5 text-[10px] font-bold text-emerald-300">
        ✓ Hoàn tất
      </span>
    ) : st === "branched" || st === "warning" ? (
      <span className="inline-flex items-center gap-1 rounded-full bg-orange-500/20 px-2 py-0.5 text-[10px] font-bold text-orange-300">
        ⚑ Rẽ nhánh
      </span>
    ) : st === "blocked" ? (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/20 px-2 py-0.5 text-[10px] font-bold text-rose-300">
        ✕ Đã chặn
      </span>
    ) : (
      <span className="inline-flex items-center gap-1 rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-medium text-slate-400">
        Chờ lượt
      </span>
    );

  return (
    <div
      className={clsx(
        "w-[248px] rounded-xl border bg-[#0D1426]/95 p-3.5 text-left text-slate-100 backdrop-blur-md transition-all duration-300 cursor-pointer",
        st === "running"
          ? "scale-[1.03] border-amber-400 shadow-[0_0_32px_rgba(251,191,36,0.42)]"
          : st === "passed"
            ? cfg.borderActive
            : st === "blocked"
              ? "border-rose-500/80 shadow-[0_0_24px_rgba(244,63,94,0.28)]"
              : st === "warning" || st === "branched"
                ? "border-orange-400/80 shadow-[0_0_22px_rgba(251,146,60,0.25)]"
                : "border-slate-700/80 opacity-80 hover:opacity-100 hover:border-slate-500",
        data.selectedNode && "ring-2 ring-white/80",
      )}
    >
      <Handle type="target" position={Position.Left} className="!h-3 !w-3 !border-2 !border-slate-900 !bg-slate-400" />
      <div className="flex items-start justify-between gap-2">
        <div className={clsx("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border", cfg.badgeBg)}>
          <Icon className={clsx("h-4 w-4", cfg.accent)} />
        </div>
        <div className="flex flex-col items-end gap-1">
          {statusPill}
          {data.latencyMs != null && st !== "idle" ? (
            <span className="font-mono text-[10px] font-semibold text-slate-300">{num(data.latencyMs)} ms</span>
          ) : null}
        </div>
      </div>

      <div className="mt-2.5 text-[13px] font-bold leading-snug text-white">{data.title}</div>
      <div className="mt-0.5 text-[11px] text-slate-400 line-clamp-1">{data.subtitle}</div>

      {data.module ? (
        <div className="mt-1.5 inline-block rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
          {data.module}
        </div>
      ) : null}

      {data.liveSummary ? (
        <div className="mt-2.5 rounded-lg border border-slate-700/70 bg-slate-900/90 p-2 text-[11px] leading-relaxed text-slate-200">
          <div className="line-clamp-2 font-medium">{data.liveSummary}</div>
          {data.highlights && data.highlights.length > 0 ? (
            <div className="mt-1.5 flex flex-wrap gap-1">
              {data.highlights.slice(0, 2).map((h) => (
                <span key={h} className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200">
                  {h}
                </span>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}

      <Handle type="source" position={Position.Right} className="!h-3 !w-3 !border-2 !border-slate-900 !bg-emerald-400" />
    </div>
  );
}

const NODE_TYPES = { arch: ArchitectureNodeCard };

export default function LiveSystem() {
  const qc = useQueryClient();
  const toast = useToast();

  const [fullscreen, setFullscreen] = useState(false);
  const [paceMode, setPaceMode] = useState<"presentation" | "realtime">("presentation");
  const [selectedSourceId, setSelectedSourceId] = useState<string>("auto");
  const [selectedTraceIdx, setSelectedTraceIdx] = useState(0);
  const [selectedNodeId, setSelectedNodeId] = useState<string>("muse_llm");
  const [showTechJson, setShowTechJson] = useState(false);
  const [customModal, setCustomModal] = useState(false);
  const [customInput, setCustomInput] = useState(
    "Cho thuê ptr mới xây Hòa Khánh Bắc, lc 2tr6/tháng, 24m2, có ml, gác lửng, giờ tự do. LH chính chủ Hoàng Nam: O9O5.123.bốn năm sáu (nhắn Zalo xem phòng).",
  );

  // Trạng thái chạy trực tiếp SSE
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamBanner, setStreamBanner] = useState<string | null>(null);
  const [liveSteps, setLiveSteps] = useState<Record<string, TraceStep> | null>(null);
  const [liveEdges, setLiveEdges] = useState<Set<string> | null>(null);
  const [livePreview, setLivePreview] = useState<PostPreview | null>(null);
  const [liveExtracted, setLiveExtracted] = useState<ExtractedVisual | null>(null);
  const [liveListingId, setLiveListingId] = useState<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const { data, isFetching, refetch } = useQuery<LiveSystemState>({
    queryKey: ["admin-live-system"],
    queryFn: () => api("/admin/live-system/state"),
    refetchInterval: isStreaming ? false : 8_000,
  });

  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  const traces = data?.recent_traces ?? [];
  const activeTrace: LiveTrace | undefined = traces[selectedTraceIdx] ?? traces[0];
  const inLiveMode = Boolean(liveSteps);

  const effectivePreview = inLiveMode ? livePreview : activeTrace?.preview;
  const effectiveExtracted = inLiveMode ? liveExtracted : activeTrace?.extracted_visual;
  const effectiveListingId = inLiveMode ? liveListingId : (activeTrace?.listing_id ?? null);

  const stepMap = useMemo(() => {
    if (liveSteps) return liveSteps;
    const map: Record<string, TraceStep> = {};
    for (const s of activeTrace?.steps ?? []) {
      map[s.node_id] = s;
    }
    return map;
  }, [liveSteps, activeTrace]);

  const activeEdgeSet = useMemo(() => {
    if (liveEdges) return liveEdges;
    if (activeTrace?.active_edges?.length) return new Set(activeTrace.active_edges);
    const sIds = new Set(Object.keys(stepMap));
    const inferred = new Set<string>();
    for (const e of data?.edges ?? []) {
      if (sIds.has(e.source) && sIds.has(e.target)) inferred.add(e.id);
    }
    return inferred;
  }, [liveEdges, activeTrace, stepMap, data?.edges]);

  const flowNodes: Node<FlowNodeData>[] = useMemo(() => {
    return (data?.nodes ?? []).map((n, idx) => {
      const st = stepMap[n.id];
      const pos =
        n.x != null && n.y != null
          ? { x: n.x, y: n.y }
          : DEFAULT_POSITIONS[n.id] ?? { x: (idx % 5) * 280 + 30, y: Math.floor(idx / 5) * 230 + 80 };
      return {
        id: n.id,
        type: "arch",
        position: pos,
        data: {
          ...n,
          liveStatus: st?.status ?? "idle",
          latencyMs: st?.latency_ms,
          liveSummary: st?.summary,
          highlights: st?.highlights,
          selectedNode: selectedNodeId === n.id,
        },
      };
    });
  }, [data?.nodes, stepMap, selectedNodeId]);

  const flowEdges: Edge[] = useMemo(() => {
    return (data?.edges ?? []).map((e) => {
      const active = activeEdgeSet.has(e.id);
      const targetStep = stepMap[e.target];
      const isWarn = targetStep?.status === "blocked" || targetStep?.status === "warning";
      const stroke = active ? (isWarn ? "#F97316" : "#34D399") : "#334155";
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        label: e.label,
        animated: active,
        style: { stroke, strokeWidth: active ? 2.8 : 1.5, opacity: active ? 1 : 0.45 },
        labelStyle: { fill: active ? "#E2E8F0" : "#64748B", fontSize: 10, fontWeight: 600 },
        labelBgStyle: { fill: "#0F172A", fillOpacity: 0.88 },
        labelBgPadding: [5, 3] as [number, number],
        labelBgBorderRadius: 4,
        markerEnd: { type: MarkerType.ArrowClosed, color: stroke, width: 16, height: 16 },
      };
    });
  }, [data?.edges, activeEdgeSet, stepMap]);

  const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

  const triggerLiveStream = useCallback(
    async (runMode: "live_crawl" | "latest_real" | "custom", customTxt?: string) => {
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;

      setIsStreaming(true);
      setLiveSteps({ crawler: { node_id: "crawler", status: "running", summary: "Đang khởi động luồng quét trực tiếp..." } });
      setLiveEdges(new Set());
      setLivePreview(null);
      setLiveExtracted(null);
      setLiveListingId(null);
      setSelectedNodeId("crawler");
      setStreamBanner("Đang kết nối nguồn thực tế và chuẩn bị bóc tách qua Muse-Spark...");

      try {
        const token = getToken();
        const apiBase = import.meta.env.VITE_API_URL ?? "";
        const bodyPayload: Record<string, unknown> = {
          mode: runMode,
          persist: false,
        };
        if (runMode === "live_crawl" && selectedSourceId !== "auto") {
          bodyPayload.source_id = Number(selectedSourceId);
        }
        if (runMode === "custom" && customTxt) {
          bodyPayload.custom_text = customTxt;
        }

        const resp = await fetch(`${apiBase}/api/admin/live-system/stream-run`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
          },
          body: JSON.stringify(bodyPayload),
          signal: ctrl.signal,
        });

        if (!resp.ok || !resp.body) {
          throw new Error(`HTTP ${resp.status}`);
        }

        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const parts = buffer.split("\n\n");
          buffer = parts.pop() ?? "";

          for (const chunk of parts) {
            const dataLine = chunk.split("\n").find((l) => l.startsWith("data: "));
            if (!dataLine) continue;
            const evt = JSON.parse(dataLine.slice(6));

            if (evt.type === "node_running") {
              setSelectedNodeId(evt.node_id);
              setStreamBanner(evt.message);
              setLiveSteps((prev) => ({
                ...(prev ?? {}),
                [evt.node_id]: { node_id: evt.node_id, status: "running", summary: evt.message },
              }));
            } else if (evt.type === "edge_active") {
              setLiveEdges((prev) => new Set([...(prev ?? []), evt.edge_id]));
            } else if (evt.type === "node_step") {
              const st: TraceStep = evt.step;
              setSelectedNodeId(st.node_id);
              setStreamBanner(`${st.summary ?? ""}`);
              if (evt.preview) setLivePreview(evt.preview);
              if (evt.partial_extracted) {
                setLiveExtracted((prev) => ({ ...(prev ?? {}), ...evt.partial_extracted }));
              }
              setLiveSteps((prev) => ({ ...(prev ?? {}), [st.node_id]: st }));
              if (paceMode === "presentation" && st.node_id !== "muse_llm") {
                await sleep(650);
              }
            } else if (evt.type === "trace_complete" && evt.trace) {
              const tr: LiveTrace = evt.trace;
              if (tr.steps?.length) {
                const finSteps: Record<string, TraceStep> = {};
                for (const s of tr.steps) finSteps[s.node_id] = s;
                setLiveSteps((prev) => ({ ...(prev ?? {}), ...finSteps }));
              }
              setLivePreview(tr.preview);
              setLiveExtracted(tr.extracted_visual);
              setLiveListingId(tr.listing_id);
              setStreamBanner(`Hoàn tất toàn trình trong ${num(tr.total_ms)} ms!`);
              toast(`Đã chạy trực quan hoàn tất trong ${num(tr.total_ms)} ms`, "success");
              qc.invalidateQueries({ queryKey: ["admin-live-system"] });
            }
          }
        }
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          toast(`Không chạy được luồng trực tiếp: ${(err as Error).message}`, "danger");
        }
      } finally {
        setIsStreaming(false);
      }
    },
    [paceMode, qc, selectedSourceId, toast],
  );

  const selectHistoryTrace = (idx: number) => {
    setSelectedTraceIdx(idx);
    setLiveSteps(null);
    setLiveEdges(null);
    setLivePreview(null);
    setLiveExtracted(null);
    setLiveListingId(null);
    setStreamBanner(null);
  };

  if (!data) {
    return (
      <DashboardLayout role="admin" title="Live System · Kiến trúc Trực quan">
        <Spinner label="Đang tải sơ đồ kiến trúc thời gian thực…" />
      </DashboardLayout>
    );
  }

  const selectedStep = stepMap[selectedNodeId];
  const selectedNodeMeta = data.nodes.find((n) => n.id === selectedNodeId);

  const studioContent = (
    <div
      className={clsx(
        "flex flex-col gap-4 rounded-2xl border border-slate-800 bg-[#060B18] p-4 text-slate-100 shadow-2xl",
        fullscreen ? "fixed inset-0 z-50 overflow-y-auto rounded-none border-0 p-5" : "",
      )}
    >
      {/* Thanh Điều Khiển Trình Chiếu Hội Đồng */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0D1426] px-4 py-3">
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-2 rounded-full border border-emerald-500/40 bg-emerald-500/15 px-3 py-1 text-xs font-bold text-emerald-300">
            <Radio className="h-3.5 w-3.5 animate-pulse" /> LIVE ARCHITECTURE
          </span>
          <div>
            <div className="text-sm font-bold text-white">Luồng Vận Hành Phòng Ơi (End-to-End Pipeline)</div>
            <div className="text-xs text-slate-400">
              Đang hiển thị {num(data.stats_24h.active_listings)} phòng thật · AI:{" "}
              <span className="font-semibold text-amber-300">{data.services.active_label ?? data.services.llm_model}</span>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Chọn nguồn quét trực tiếp"
            value={selectedSourceId}
            onChange={(e) => setSelectedSourceId(e.target.value)}
            className="h-9 rounded-lg border border-slate-700 bg-slate-900 px-3 text-xs font-semibold text-slate-200 focus:border-sky-400 focus:outline-none"
          >
            <option value="auto">Nguồn tự động (Chợ Tốt / HelpRent)</option>
            {data.crawlable_sources.map((s) => (
              <option key={s.id} value={String(s.id)}>
                {s.name} ({num(s.active_listings)} phòng)
              </option>
            ))}
          </select>

          <button
            type="button"
            disabled={isStreaming}
            onClick={() => triggerLiveStream("live_crawl")}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-gradient-to-r from-orange-500 to-amber-500 px-3.5 text-xs font-bold text-slate-950 shadow-md transition hover:brightness-110 disabled:opacity-60 cursor-pointer"
          >
            {isStreaming ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Zap className="h-3.5 w-3.5" />}
            Quét Bài Mới & Gọi Muse
          </button>

          <button
            type="button"
            disabled={isStreaming}
            onClick={() => triggerLiveStream("latest_real")}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 text-xs font-semibold text-sky-200 transition hover:bg-sky-500/25 disabled:opacity-60 cursor-pointer"
          >
            <Play className="h-3.5 w-3.5" /> Chạy Lại Bài Thực Tế
          </button>

          <button
            type="button"
            onClick={() => setCustomModal((v) => !v)}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 text-xs font-semibold text-slate-200 transition hover:border-slate-500 cursor-pointer"
          >
            Nhập bài thử Hội đồng
          </button>

          <button
            type="button"
            onClick={() => setPaceMode((m) => (m === "presentation" ? "realtime" : "presentation"))}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 text-xs font-semibold text-slate-300 hover:border-slate-500 cursor-pointer"
            title="Chế độ Thuyết trình giữ nhịp 0.65s ở mỗi bước CPU để Hội đồng kịp quan sát đường đi của hạt dữ liệu"
          >
            <Activity className="h-3.5 w-3.5 text-violet-400" />
            {paceMode === "presentation" ? "Nhịp: Thuyết trình" : "Nhịp: Tốc độ thật"}
          </button>

          <button
            type="button"
            onClick={() => refetch()}
            className="inline-flex h-9 items-center justify-center rounded-lg border border-slate-700 bg-slate-900 px-2.5 text-slate-300 hover:text-white cursor-pointer"
            title="Làm mới trạng thái"
          >
            <RefreshCw className={clsx("h-3.5 w-3.5", isFetching && "animate-spin")} />
          </button>

          <button
            type="button"
            onClick={() => setFullscreen((f) => !f)}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-600 bg-slate-800 px-3 text-xs font-semibold text-white hover:bg-slate-700 cursor-pointer"
          >
            {fullscreen ? <Minimize2 className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
            {fullscreen ? "Thu nhỏ" : "Toàn màn hình"}
          </button>
        </div>
      </div>

      {/* Ô nhập bài thử trực tiếp khi Giám khảo Hội đồng yêu cầu */}
      {customModal ? (
        <div className="rounded-xl border border-amber-500/40 bg-[#0F172A] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <div className="text-xs font-bold uppercase tracking-wider text-amber-300">
              Thử nghiệm trực tiếp bài đăng bất kỳ trước Hội đồng (vẫn chạy thật qua ML CPU + Muse-Spark + Rule-Base)
            </div>
            <button type="button" onClick={() => setCustomModal(false)} className="text-xs text-slate-400 hover:text-white">
              Đóng
            </button>
          </div>
          <textarea
            rows={2}
            value={customInput}
            onChange={(e) => setCustomInput(e.target.value)}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 text-sm text-slate-100 focus:border-amber-400 focus:outline-none"
          />
          <div className="flex flex-wrap justify-between gap-2">
            <div className="flex flex-wrap gap-2 text-xs">
              <button
                type="button"
                onClick={() =>
                  setCustomInput(
                    "Cho thuê ptr mới xây Hòa Khánh Bắc, lc 2tr6/tháng, 24m2, có ml, gác lửng, không nuôi thú cưng. LH chính chủ Hoàng Nam: O9O5.123.bốn năm sáu (nhắn Zalo).",
                  )
                }
                className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:border-emerald-400 cursor-pointer"
              >
                Mẫu 1: Bài chuẩn + SĐT lách chữ
              </button>
              <button
                type="button"
                onClick={() =>
                  setCustomInput(
                    "Mình là sinh viên năm nhất ĐH Bách Khoa cần tìm phòng trọ quanh Hòa Khánh tài chính dưới 2tr5 có gác lửng, ai có chỉ giúp em với ạ!",
                  )
                }
                className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:border-rose-400 cursor-pointer"
              >
                Mẫu 2: Tin tìm phòng (ML chặn sớm 0 token)
              </button>
              <button
                type="button"
                onClick={() =>
                  setCustomInput(
                    "Xả gấp căn hộ Studio full nội thất sát biển Mỹ Khê Sơn Trà 32m2 giá sốc chỉ hôm nay 900k/tháng! Chuyển khoản giữ phòng online không cần xem phòng, LH 0905112233.",
                  )
                }
                className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:border-orange-400 cursor-pointer"
              >
                Mẫu 3: Bẫy lừa cọc giá rẻ (Chuyển sang Kiểm duyệt)
              </button>
            </div>
            <button
              type="button"
              disabled={isStreaming || !customInput.trim()}
              onClick={() => {
                setCustomModal(false);
                triggerLiveStream("custom", customInput);
              }}
              className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-4 py-1.5 text-xs font-bold text-slate-950 hover:bg-amber-300 cursor-pointer"
            >
              <Play className="h-3.5 w-3.5" /> Đẩy vào Sơ đồ n8n
            </button>
          </div>
        </div>
      ) : null}

      {/* Thanh trạng thái bước đang chạy */}
      {streamBanner ? (
        <div className="flex items-center justify-between rounded-lg border border-amber-400/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          <span className="flex items-center gap-2 font-semibold">
            {isStreaming ? <Loader2 className="h-4 w-4 animate-spin text-amber-300" /> : <CheckCircle2 className="h-4 w-4 text-emerald-400" />}
            {streamBanner}
          </span>
          <span className="font-mono text-[11px] text-slate-400">Bấm vào bất kỳ khối Node nào bên dưới để soi chi tiết</span>
        </div>
      ) : null}

      {/* CANVAS ĐỒ THỊ N8N (@xyflow/react) */}
      <div className={clsx("relative w-full overflow-hidden rounded-xl border border-slate-800 bg-[#050914]", fullscreen ? "h-[52vh] min-h-[430px]" : "h-[470px]")}>
        <ReactFlow
          nodes={flowNodes}
          edges={flowEdges}
          nodeTypes={NODE_TYPES}
          onNodeClick={(_, node) => setSelectedNodeId(node.id)}
          fitView
          fitViewOptions={{ padding: 0.14 }}
          minZoom={0.35}
          maxZoom={1.5}
          proOptions={{ hideAttribution: true }}
        >
          <Background color="#1E293B" gap={22} size={1.5} />
          <Controls className="!border-slate-700 !bg-slate-900 [&>button]:!border-slate-700 [&>button]:!bg-slate-900 [&>button]:!fill-slate-200" />
        </ReactFlow>

        {/* Chú giải trạng thái góc dưới trái */}
        <div className="pointer-events-none absolute bottom-3 left-3 flex flex-wrap gap-3 rounded-lg border border-slate-800 bg-slate-950/90 px-3 py-1.5 text-[11px] text-slate-300">
          <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-amber-400 animate-ping" /> Đang xử lý</span>
          <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-emerald-400" /> Đạt & Đi tiếp</span>
          <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-orange-400" /> Gộp trùng / Kiểm duyệt</span>
          <span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-rose-500" /> Chặn rác sớm</span>
        </div>
      </div>

      {/* THANH TRỰC QUAN HÓA BƯỚC ĐANG SOI (Bấm Node trên đồ thị hoặc bấm nút bước bên dưới) */}
      <div className="rounded-xl border border-slate-800 bg-[#0B1222] px-4 py-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="font-bold uppercase tracking-wider text-slate-400">Đang soi bước:</span>
            <span className="rounded-md border border-sky-500/40 bg-sky-500/15 px-2.5 py-0.5 font-bold text-sky-200">
              {selectedNodeMeta?.title ?? selectedNodeId}
            </span>
            {selectedNodeMeta?.module ? (
              <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                {selectedNodeMeta.module}
              </span>
            ) : null}
            {selectedStep?.latency_ms != null ? (
              <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-emerald-300">
                {selectedStep.latency_ms} ms
              </span>
            ) : null}
          </div>
          <div className="flex flex-wrap gap-1">
            {data.nodes.map((n) => {
              const st = stepMap[n.id];
              const isSel = selectedNodeId === n.id;
              return (
                <button
                  key={n.id}
                  type="button"
                  onClick={() => setSelectedNodeId(n.id)}
                  className={clsx(
                    "rounded-md border px-2 py-0.5 text-[11px] font-semibold transition cursor-pointer",
                    isSel
                      ? "border-sky-400 bg-sky-500/20 text-white"
                      : st?.status === "running"
                        ? "border-amber-400 bg-amber-500/20 text-amber-200 animate-pulse"
                        : st?.status === "passed"
                          ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300 hover:border-emerald-400"
                          : st?.status === "blocked"
                            ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
                            : st?.status === "warning" || st?.status === "branched"
                              ? "border-orange-500/40 bg-orange-500/10 text-orange-300"
                              : "border-slate-800 bg-slate-900 text-slate-500 hover:text-slate-300",
                  )}
                >
                  {n.step ?? n.title.split(".")[0]}
                </button>
              );
            })}
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="text-slate-200">
            {selectedStep?.summary ?? selectedNodeMeta?.subtitle ?? "Bấm chọn 1 bước để xem chi tiết luồng xử lý."}
          </div>
          {selectedStep?.highlights?.length ? (
            <div className="flex flex-wrap gap-1.5">
              {selectedStep.highlights.map((h) => (
                <span key={h} className="rounded-full border border-slate-700 bg-slate-800/90 px-2.5 py-0.5 text-[11px] font-semibold text-amber-200">
                  {h}
                </span>
              ))}
            </div>
          ) : null}
        </div>
      </div>

      {/* 3 KHUNG TRỰC QUAN HÓA DỮ LIỆU THẬT (Thay cho JSON thô sơ) */}
      <div className="grid gap-4 lg:grid-cols-3">
        {/* Khung 1: Preview Bài Viết Thật Đang Quét */}
        <div className="rounded-xl border border-slate-800 bg-[#0D1426] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-sky-300">
              <Globe className="h-4 w-4" /> Bước 1 · Bài Viết Thật Quét Về
            </span>
            {effectivePreview?.url ? (
              <a
                href={effectivePreview.url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-xs font-semibold text-sky-400 hover:underline"
              >
                Bài gốc <ExternalLink className="h-3 w-3" />
              </a>
            ) : null}
          </div>

          {effectivePreview ? (
            <div className="space-y-3">
              <div className="flex gap-3">
                <div className="h-20 w-24 shrink-0 overflow-hidden rounded-lg border border-slate-700 bg-slate-900">
                  <RoomPhoto src={effectivePreview.images?.[0] ?? null} alt={effectivePreview.title_hint} className="h-full w-full object-cover" />
                </div>
                <div className="min-w-0 flex-1 space-y-1">
                  <span className="inline-block rounded bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold text-sky-300">
                    {effectivePreview.source_name}
                  </span>
                  <div className="line-clamp-2 text-sm font-bold text-white">{effectivePreview.title_hint}</div>
                </div>
              </div>
              <div className="max-h-[125px] overflow-y-auto rounded-lg border border-slate-800 bg-slate-950/80 p-3 text-xs leading-relaxed text-slate-300">
                {effectivePreview.raw_text}
              </div>
            </div>
          ) : (
            <div className="flex items-center gap-2.5 rounded-lg border border-sky-500/30 bg-sky-500/10 p-5 text-xs text-sky-200">
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-sky-300" />
              <span>Đang kết nối cổng thu thập thực tế và tải nội dung + ảnh gốc của bài đăng…</span>
            </div>
          )}
        </div>

        {/* Khung 2: Trực Quan Hóa Muse-Spark LLM & Hậu Kiểm Rule-Base */}
        <div className="rounded-xl border border-amber-500/30 bg-[#0D1426] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-amber-300">
              <Sparkles className="h-4 w-4" /> Bước 4 & 5 · Muse-Spark + Hậu Kiểm
            </span>
            <button
              type="button"
              onClick={() => setShowTechJson((v) => !v)}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300 hover:text-white cursor-pointer"
            >
              <Code2 className="h-3 w-3" /> {showTechJson ? "Xem Thẻ Trực Quan" : "JSON Kỹ Thuật"}
            </button>
          </div>

          {showTechJson && selectedStep ? (
            <div className="space-y-2">
              <div className="text-xs font-semibold text-white">
                {selectedNodeMeta?.title} · {selectedStep.latency_ms ?? 0} ms
              </div>
              <pre className="max-h-[185px] overflow-auto rounded-lg border border-slate-800 bg-slate-950 p-2.5 font-mono text-[11px] text-emerald-300">
                {JSON.stringify(selectedStep.detail ?? selectedStep, null, 2)}
              </pre>
            </div>
          ) : effectiveExtracted?.price ? (
            <div className="space-y-2.5">
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded-lg border border-slate-800 bg-slate-900/90 p-2.5">
                  <div className="text-[11px] text-slate-400">Giá thuê bóc tách</div>
                  <div className="text-base font-extrabold text-amber-300">{fullVnd(effectiveExtracted.price)}</div>
                  <div className="text-[11px] text-slate-400">
                    {effectiveExtracted.area ? `${effectiveExtracted.area} m²` : "Chưa rõ m²"} · {effectiveExtracted.room_type_label ?? "Phòng trọ"}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-900/90 p-2.5">
                  <div className="text-[11px] text-slate-400">Khu vực chuẩn hóa</div>
                  <div className="text-sm font-bold text-white truncate">{effectiveExtracted.district ?? "Đà Nẵng"}</div>
                  <div className="text-[11px] text-slate-400 truncate">{effectiveExtracted.address ?? "Đã đối chiếu bản đồ ĐN"}</div>
                </div>
              </div>

              {/* Khối SĐT & Zalo đã xác thực */}
              <div className="flex items-center justify-between rounded-lg border border-teal-500/30 bg-teal-500/10 px-3 py-2">
                <div className="flex items-center gap-2 text-xs">
                  <Phone className="h-4 w-4 text-teal-300" />
                  <div>
                    <div className="font-bold text-white">
                      {effectiveExtracted.phone_formatted ?? effectiveExtracted.contact_phone ?? "Không có SĐT (Chặn ảo giác)"}
                    </div>
                    {effectiveExtracted.contact_name ? (
                      <div className="text-[11px] text-teal-200">Liên hệ: {effectiveExtracted.contact_name}</div>
                    ) : null}
                  </div>
                </div>
                {effectiveExtracted.has_zalo ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-[#0068FF] px-2.5 py-0.5 text-[11px] font-bold text-white">
                    <MessageCircle className="h-3 w-3" /> {effectiveExtracted.zalo_status === "confirmed" ? "Zalo xác nhận" : "Có Zalo"}
                  </span>
                ) : (
                  <span className="text-[11px] text-slate-400">Không Zalo</span>
                )}
              </div>

              {/* Tiện ích có bằng chứng */}
              <div className="flex flex-wrap gap-1.5">
                {(effectiveExtracted.amenity_labels ?? effectiveExtracted.amenities ?? []).slice(0, 6).map((am) => (
                  <span key={am} className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-[11px] font-medium text-slate-200">
                    ✓ {am}
                  </span>
                ))}
              </div>
            </div>
          ) : isStreaming ? (
            <div className="space-y-2.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3.5 text-xs text-amber-100">
              <div className="flex items-center gap-2 font-bold text-amber-300">
                <Loader2 className="h-4 w-4 animate-spin" />
                {stepMap.muse_llm?.status === "running"
                  ? "Đang gọi trực tiếp Muse-Spark qua Noise WebSocket…"
                  : "Đang đi qua tầng Tiền lọc & Phân loại ML CPU…"}
              </div>
              <div className="space-y-1 text-[11px] text-slate-300">
                <div>1. Giải mã từ lóng BĐS Đà Nẵng (ptr, ml, kcc, gtd, lc, nhs…)</div>
                <div>2. Bóc tách 15 trường chuẩn JSON Schema & tiện ích có bằng chứng</div>
                <div>3. Giải mã SĐT lách chữ (O9O5 / bốn năm sáu) & đối chiếu chống ảo giác</div>
              </div>
            </div>
          ) : (
            <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200">
              <div className="font-bold">Bài đăng đã bị chặn trước tầng Muse-Spark LLM</div>
              <div className="mt-1 text-rose-300/90">{effectiveExtracted?.reason ?? "Tiết kiệm 100% chi phí gọi mô hình ngôn ngữ lớn."}</div>
            </div>
          )}
        </div>

        {/* Khung 3: Định Giá XAI, Điểm Rủi Ro & Đích Đến Cuối Cùng */}
        <div className="rounded-xl border border-emerald-500/30 bg-[#0D1426] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-emerald-300">
              <TrendingUp className="h-4 w-4" /> Bước 7–10 · Thẩm Định & Duyệt Web
            </span>
            {effectiveListingId ? (
              <Link
                to={`/phong/${effectiveListingId}`}
                className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 px-2.5 py-0.5 text-xs font-bold text-emerald-300 hover:bg-emerald-500/30"
              >
                Phòng #{effectiveListingId} <ArrowUpRight className="h-3.5 w-3.5" />
              </Link>
            ) : null}
          </div>

          {effectiveExtracted?.ai_mid_price || (!isStreaming && effectiveExtracted?.price) ? (
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded-lg border border-slate-800 bg-slate-900/90 p-2.5">
                  <div className="text-[11px] text-slate-400">Định giá ML + Phân khúc</div>
                  <div className="text-sm font-bold text-fuchsia-300">
                    {effectiveExtracted?.ai_mid_price ? shortVnd(effectiveExtracted.ai_mid_price) : "—"}
                  </div>
                  {effectiveExtracted?.monthly_total ? (
                    <div className="text-[11px] text-slate-400">Thực trả/tháng: {shortVnd(effectiveExtracted.monthly_total)}</div>
                  ) : null}
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-900/90 p-2.5">
                  <div className="text-[11px] text-slate-400">Điểm rủi ro & Chất lượng</div>
                  <div
                    className={clsx(
                      "text-sm font-bold",
                      (effectiveExtracted?.risk_score ?? 0) >= 65
                        ? "text-rose-400"
                        : (effectiveExtracted?.risk_score ?? 0) >= 35
                          ? "text-amber-300"
                          : "text-emerald-400",
                    )}
                  >
                    Risk {effectiveExtracted?.risk_score ?? 0}/100 · ★ {effectiveExtracted?.quality_score ?? 7.5}/10
                  </div>
                  <div className="text-[11px] text-slate-400">
                    {(effectiveExtracted?.risk_score ?? 0) >= 65 ? "Tự ẩn · Đưa vào Kiểm duyệt" : "An toàn · Hiển thị công khai"}
                  </div>
                </div>
              </div>

              {(effectiveExtracted?.risk_score ?? 0) >= 65 ? (
                <div className="flex items-center justify-between rounded-lg border border-orange-500/40 bg-orange-500/15 p-3 text-xs text-orange-200">
                  <div>
                    <div className="font-bold">Đã chuyển sang Hàng đợi Kiểm duyệt Admin</div>
                    <div className="text-[11px] text-orange-200/80">
                      {(effectiveExtracted?.risk_reasons ?? [])[0] ?? "Phát hiện dấu hiệu giá bất thường / giục cọc"}
                    </div>
                  </div>
                  <Link to="/admin/kiem-duyet" className="shrink-0 rounded-lg bg-orange-500 px-3 py-1.5 font-bold text-slate-950">
                    Mở Kiểm duyệt
                  </Link>
                </div>
              ) : (
                <div className="flex items-center justify-between rounded-lg border border-emerald-500/35 bg-emerald-500/10 p-3 text-xs text-emerald-200">
                  <div>
                    <div className="font-bold">Đã duyệt tự động lên Website & Elasticsearch</div>
                    <div className="text-[11px] text-emerald-300/80">SĐT tự động che 3 số cuối với khách chưa đăng nhập</div>
                  </div>
                  {effectiveListingId ? (
                    <Link to={`/phong/${effectiveListingId}`} className="shrink-0 rounded-lg bg-emerald-400 px-3 py-1.5 font-bold text-slate-950">
                      Xem trên Web
                    </Link>
                  ) : null}
                </div>
              )}
            </div>
          ) : isStreaming ? (
            <div className="flex items-center gap-2.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-4 text-xs text-emerald-200">
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-emerald-300" />
              <span>Đang chờ thực thể từ Muse-Spark để chạy GradientBoosting XAI & chấm 9 luật rủi ro…</span>
            </div>
          ) : (
            <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs text-slate-300">
              <Copy className="h-4 w-4 text-slate-400" />
              <span>Luồng xử lý kết thúc sớm tại tầng lọc đầu vào (không ghi vào cơ sở dữ liệu).</span>
            </div>
          )}
        </div>
      </div>

      {/* Dải Lịch Sử Các Bài Thật Vừa Đi Qua Pipeline (Bấm để phát lại trên đồ thị) */}
      <div className="rounded-xl border border-slate-800 bg-[#0D1426] p-3">
        <div className="mb-2 flex items-center justify-between text-xs">
          <span className="font-bold text-slate-300">Các bài đăng thực tế vừa đi qua hệ thống (bấm chọn để xem đường đi trên sơ đồ):</span>
          <span className="text-slate-400">
            24h qua: Thu thập <strong className="text-white">{num(data.stats_24h.collected)}</strong> · Mới{" "}
            <strong className="text-emerald-400">+{num(data.stats_24h.valid)}</strong> · Gộp trùng{" "}
            <strong className="text-sky-300">{num(data.stats_24h.merged)}</strong> · Chờ duyệt{" "}
            <strong className="text-orange-300">{num(data.stats_24h.moderation_queue)}</strong>
          </span>
        </div>
        <div className="flex gap-2 overflow-x-auto pb-1">
          {traces.map((tr, i) => {
            const selected = !liveSteps && i === selectedTraceIdx;
            return (
              <button
                key={tr.trace_id}
                type="button"
                onClick={() => selectHistoryTrace(i)}
                className={clsx(
                  "flex shrink-0 items-center gap-2 rounded-lg border px-3 py-2 text-left text-xs transition cursor-pointer",
                  selected
                    ? "border-amber-400 bg-amber-500/15 text-white"
                    : "border-slate-800 bg-slate-900/80 text-slate-300 hover:border-slate-600",
                )}
              >
                <span
                  className={clsx(
                    "h-2 w-2 rounded-full",
                    tr.final_outcome === "rejected"
                      ? "bg-rose-500"
                      : tr.final_outcome === "moderation"
                        ? "bg-orange-400"
                        : "bg-emerald-400",
                  )}
                />
                <div className="max-w-[210px]">
                  <div className="truncate font-semibold">{tr.preview.title_hint}</div>
                  <div className="truncate text-[10px] text-slate-400">
                    {tr.preview.source_name} · {timeAgo(tr.started_at)}
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );

  if (fullscreen) {
    return studioContent;
  }

  return (
    <DashboardLayout
      role="admin"
      title="Live System · Kiến trúc Trực quan (n8n)"
      sub="Trực quan hóa thời gian thực toàn bộ hành trình bài đăng: Quét nguồn → ML CPU → Muse-Spark LLM → Hậu kiểm Rule-Base → Định giá & Rủi ro → Kiểm duyệt / Website"
      right={
        <>
          <Badge tone="Success" dot>100% Dữ liệu thật</Badge>
          <Button variant="secondary" to="/admin/pipeline">Xem số liệu Pipeline</Button>
        </>
      }
    >
      {studioContent}
    </DashboardLayout>
  );
}
