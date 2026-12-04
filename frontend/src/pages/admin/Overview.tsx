import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Check, ClipboardCheck, Copy, Database, Flag, Globe, HardDrive, OctagonX, Play, RotateCcw, Search, ShieldAlert, ShieldCheck, SlidersHorizontal, Sparkles, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";
import { DashboardLayout, Table } from "../../components/Dashboard";
import { Badge, Bar, Button, Card, IconBox, Spinner, StatCard, Toggle, useToast, type Tone } from "../../components/ui";
import { api } from "../../lib/api";
import { fullVnd, num, timeAgo } from "../../lib/format";

export type PipelineStage = { key: string; label: string; tool: string; count: number; merged?: number; removed?: number };
export type PipelineRun = {
  scope?: "24h" | "run";
  started_at: string;
  duration_s?: number | null;
  status: string;
  runs?: number;
  last_run_at?: string | null;
  window_hours?: number;
  stages: PipelineStage[];
};

export type CrawlBucket = { runs: number; collected: number; new: number; dup: number; filtered: number; errors: number };
export type CrawlWindow = CrawlBucket & { hours: number; since: string; until: string; last_run_at: string | null; by_group: { website: CrawlBucket; fb_group: CrawlBucket } };
export type ServiceStatus = { elasticsearch: boolean; llm?: boolean; llm_model: string; queue: string };

export function offServices(s: ServiceStatus): string[] {
  const off: string[] = [];
  if (!s.elasticsearch) off.push("Elasticsearch");
  if (s.llm === false) off.push("LLM");
  return off;
}

type OverviewSource = {
  id: number;
  name: string;
  raw_name?: string;
  kind: string;
  source_group?: "website" | "fb_group";
  is_collector?: boolean;
  group_id?: string | null;
  posts_crawled?: number;
  active_listings?: number;
  new_24h?: number;
  total_new?: number;
  profile_id?: string | null;
  start_url?: string;
  connector_type: string;
  status: string;
  last_run_at: string | null;
  last_new: number;
  error_rate: number;
  enabled: boolean;
};

type AdminOverviewResponse = {
  dataset?: { mode: string; label?: string };
  kpis: { collected_24h: number; valid_24h: number; valid_rate: number; merged_24h: number; merged_rate: number; filtered_24h?: number; filtered_rate?: number; ai_cost_today: number; ai_cost_per_listing: number };
  services: ServiceStatus;
  crawler_control?: { paused: boolean; paused_at: string | null; restorable_count: number };
  window?: CrawlWindow;
  moderation?: { queue: number; ai_flagged: number; reported_listings: number; pending: number; reports_new: number; high_risk: number };
  pipeline: PipelineRun | null;
  sources: OverviewSource[];
  llm_usage: { task: string; model: string; calls: number }[];
  eval: { f1: number; json_valid: number; search_latency_s: number };
  budget: { used: number; monthly: number };
};

const STAGE_ICON: Record<string, LucideIcon> = { collect: Database, clean: SlidersHorizontal, extract: Sparkles, dedupe: Copy, risk: ShieldCheck, index: Search };
export const SRC_STATUS: Record<string, [string, Tone]> = { ok: ["Hoạt động", "Success"], running: ["Đang chạy", "Info"], error: ["Bị chặn / lỗi", "Danger"], paused: ["Tạm dừng", "Neutral"] };

const API_COLLECTOR_CONNECTORS = new Set([
  "rest_api",
  "chotot_gateway",
  "trpc_json",
  "nextjs_data",
  "html_static",
  "html_playwright",
  "community_api",
]);

export function isCollectorSource(s: OverviewSource): boolean {
  if (typeof s.is_collector === "boolean") return s.is_collector;
  if (s.kind === "internal" || s.kind === "sample") return false;
  return s.kind === "scrapy" || s.kind === "playwright" || API_COLLECTOR_CONNECTORS.has(s.connector_type);
}

function sourceDomainLabel(url?: string): string | null {
  if (!url) return null;
  try {
    return new URL(url).hostname.replace(/^www\./i, "");
  } catch {
    return null;
  }
}

function sortRealtimeSources(items: OverviewSource[]): OverviewSource[] {
  return [...items].sort((a, b) => {
    const rankA = a.status === "running" ? 2 : a.enabled ? 1 : 0;
    const rankB = b.status === "running" ? 2 : b.enabled ? 1 : 0;
    if (rankA !== rankB) return rankB - rankA;
    const dbA = a.active_listings ?? 0;
    const dbB = b.active_listings ?? 0;
    if (dbA !== dbB) return dbB - dbA;
    const totA = a.total_new ?? 0;
    const totB = b.total_new ?? 0;
    if (totA !== totB) return totB - totA;
    const tA = a.last_run_at ? Date.parse(a.last_run_at) : 0;
    const tB = b.last_run_at ? Date.parse(b.last_run_at) : 0;
    return tB - tA;
  });
}
export function isFbGroupSource(s: { source_group?: string; profile_id?: string | null; start_url?: string; name: string }): boolean {
  if (s.source_group) return s.source_group === "fb_group";
  const pid = (s.profile_id ?? "").toLowerCase();
  const url = (s.start_url ?? "").toLowerCase();
  const name = s.name.toLowerCase();
  return pid.startsWith("fb-group-") || pid === "facebook-groups" || url.includes("facebook.com/groups") || name.includes("fb ") || name.includes("facebook");
}

export function PipelineFlow({ p }: { p: PipelineRun }) {
  return (
    <div className="flex flex-col items-stretch gap-2 xl:flex-row xl:items-center">
      {p.stages.map((s, i) => {
        const Icon = STAGE_ICON[s.key] ?? Database;
        const llm = s.key === "extract";
        return (
          <div key={s.key} className="flex flex-1 items-center gap-2">
            <div className={`flex-1 space-y-1.5 rounded-lg border p-4 ${llm ? "border-violet bg-violet-50" : "border-line bg-canvas"}`}>
              <IconBox icon={Icon} tone={llm ? "violet" : "primary"} size={36} className={llm ? "bg-surface" : ""} />
              <div className="text-sm font-semibold">{s.label}</div>
              <div className="caption">{s.tool}</div>
              <div className={`text-h3 ${s.key === "index" ? "text-success" : ""}`}>{num(s.count)}</div>
              {s.merged != null && <div className="caption">đã gộp {num(s.merged)} tin trùng</div>}
              {s.removed != null && <div className="caption">loại {num(s.removed)} tin spam / quá hạn / lỗi</div>}
            </div>
            {i < p.stages.length - 1 && <ArrowRight className="hidden h-[18px] w-[18px] shrink-0 text-ink-3 xl:block" />}
          </div>
        );
      })}
    </div>
  );
}

function LinkCard({ to, ...card }: { to: string; label: string; value: string; delta: string; tone?: "success" | "muted" }) {
  return (
    <Link to={to} className="focus-ring block rounded-xl transition hover:-translate-y-0.5 hover:shadow-md">
      <StatCard {...card} />
    </Link>
  );
}

const TILE_TONE = { danger: "danger", warning: "warning", primary: "primary", muted: "muted" } as const;

function ShortcutTile({ to, icon, tone, label, value, hint }: { to: string; icon: LucideIcon; tone: keyof typeof TILE_TONE; label: string; value: string; hint: string }) {
  return (
    <Link to={to} className="focus-ring card flex items-center gap-3 p-4 transition hover:-translate-y-0.5 hover:border-line-strong hover:shadow-md">
      <IconBox icon={icon} tone={TILE_TONE[tone]} size={40} />
      <div className="min-w-0 flex-1">
        <div className="text-[13px] text-ink-3">{label}</div>
        <div className="text-xl font-bold leading-tight">{value}</div>
        <div className="caption truncate">{hint}</div>
      </div>
      <ArrowRight className="h-4 w-4 shrink-0 text-ink-3" aria-hidden="true" />
    </Link>
  );
}

export default function AdminOverview() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<AdminOverviewResponse>({
    queryKey: ["ad-ov"],
    queryFn: () => api("/admin/overview"),
    refetchInterval: 8_000,
  });
  const runnableCount = data?.sources.filter((s) => s.enabled && isCollectorSource(s)).length ?? 0;
  const stoppableCount = data?.sources.filter((s) => (s.enabled || s.status === "running") && isCollectorSource(s)).length ?? 0;

  const stopAll = useMutation<
    { paused: boolean; stopped_sources: number; aborted_runs: number; purged_queue: number; restorable_count: number },
    Error,
    "all" | "web" | "fb"
  >({
    mutationFn: (scope = "all") => api("/admin/sources/stop-all", { method: "POST", body: { scope } }),
    onSuccess: (res) => {
      const extra = res.aborted_runs > 0 || res.purged_queue > 0 ? ` (ngắt ${res.aborted_runs} lượt đang chạy, xóa ${res.purged_queue} hàng đợi)` : "";
      toast(`Đã ngừng thu thập ${res.stopped_sources} nguồn${extra}`, "info");
      qc.invalidateQueries();
    },
    onError: (error: Error) => toast(error.message, "danger"),
  });

  const resumeAll = useMutation<{ paused: boolean; restored_count: number }, Error, "all" | "web" | "fb">({
    mutationFn: (scope = "all") => api("/admin/sources/resume-all", { method: "POST", body: { scope } }),
    onSuccess: (res) => {
      toast(`Đã bật lại ${res.restored_count} nguồn thu thập tự động`, "success");
      qc.invalidateQueries();
    },
    onError: (error: Error) => toast(error.message, "danger"),
  });

  const run = useMutation<{ queued_count: number; skipped_count: number }, Error, "all" | "web" | "fb">({
    mutationFn: (scope = "all") => api("/admin/sources/run-enabled", { body: { scope } }),
    onSuccess: (result, scope) => {
      const label = scope === "fb" ? "AI Bot Group FB" : scope === "web" ? "nguồn Website" : "nguồn";
      if (result.queued_count > 0) {
        const skipped = result.skipped_count ? `; bỏ qua ${result.skipped_count} nguồn chưa đủ điều kiện` : "";
        toast(`Đã bắt đầu thu thập từ ${result.queued_count} ${label}${skipped}`, "success");
      } else {
        toast(`Chưa có ${label} đủ điều kiện đang bật.`, "danger");
      }
      qc.invalidateQueries();
    },
    onError: (error: Error) => toast(error.message, "danger"),
  });

  const toggle = useMutation({
    mutationFn: ({ id, enabled }: { id: number; enabled: boolean }) => api(`/admin/sources/${id}`, { method: "PATCH", body: { enabled } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ad-ov"] }),
  });

  if (!data) return <DashboardLayout role="admin" title="Tổng quan hệ thống"><Spinner /></DashboardLayout>;
  const k = data.kpis;
  const p = data.pipeline;
  const mod = data.moderation;
  const off = offServices(data.services);
  const filtered = k.filtered_24h ?? Math.max(0, k.collected_24h - k.valid_24h - k.merged_24h);
  const filteredRate = k.filtered_rate ?? (k.collected_24h ? Math.round((filtered / k.collected_24h) * 1000) / 10 : 0);
  const pct = (v: number) => `${String(v).replace(".", ",")}%`;
  const win = data.window;

  const fbSources = sortRealtimeSources(data.sources.filter((s) => isFbGroupSource(s) && isCollectorSource(s)));
  const webSources = sortRealtimeSources(data.sources.filter((s) => !isFbGroupSource(s) && isCollectorSource(s)));
  const enabledFbCount = fbSources.filter((s) => s.enabled).length;
  const enabledWebCount = webSources.filter((s) => s.enabled).length;

  return (
    <DashboardLayout
      role="admin"
      title="Tổng quan hệ thống"
      sub={`Dữ liệu tin đăng phòng trọ Đà Nẵng · ${data.services.elasticsearch ? "Elasticsearch" : "tìm kiếm SQL"} · ${data.services.llm_model}`}
      right={
        <>
          {data.dataset?.mode === "demo" && <Badge tone="Warning">Dữ liệu minh họa</Badge>}
          <Badge tone="Success" dot>{off.length ? "Hệ thống hoạt động" : "Tất cả dịch vụ hoạt động"}</Badge>
          {off.length > 0 && (
            <span title="Dịch vụ tùy chọn đang tắt: hệ thống tự chuyển sang tìm kiếm SQL và bộ luật + ML CPU">
              <Badge tone="Neutral">{off.join(", ")} đang tắt</Badge>
            </span>
          )}
          {data.crawler_control?.paused && stoppableCount === 0 ? (
            <Badge tone="Warning" dot>Đang tạm dừng thu thập</Badge>
          ) : null}
          {stoppableCount > 0 ? (
            <Button
              variant="secondary"
              className="border-danger/40 bg-danger-50 text-danger hover:border-danger hover:bg-danger/15"
              icon={<OctagonX className="h-4 w-4" />}
              loading={stopAll.isPending}
              onClick={() => stopAll.mutate("all")}
            >
              Ngừng tất cả nguồn
            </Button>
          ) : (data.crawler_control?.restorable_count ?? 0) > 0 || data.crawler_control?.paused ? (
            <Button
              variant="secondary"
              icon={<RotateCcw className="h-4 w-4" />}
              loading={resumeAll.isPending}
              onClick={() => resumeAll.mutate("all")}
            >
              Bật lại tất cả nguồn
            </Button>
          ) : null}
          <span title={runnableCount ? `Chạy tất cả ${runnableCount} nguồn đang bật` : "Hãy bật ít nhất một nguồn thu thập"}>
            <Button variant="secondary" loading={run.isPending} disabled={!runnableCount} onClick={() => run.mutate("all")}>Chạy tất cả nguồn</Button>
          </span>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <LinkCard to="/admin/pipeline" label="Tin thu thập 24 giờ" value={num(k.collected_24h)} delta={win ? `${num(win.runs)} lượt chạy · Website ${num(win.by_group.website.collected)} · Group FB ${num(win.by_group.fb_group.collected)}` : "Từ Website & Group FB đang bật"} />
        <LinkCard to="/admin/pipeline" label="Tin mới hợp lệ" value={num(k.valid_24h)} delta={`${pct(k.valid_rate)} tổng thu thập · đã lưu vào DB`} tone="muted" />
        <LinkCard to="/admin/pipeline" label="Tin trùng đã gộp" value={num(k.merged_24h)} delta={`${pct(k.merged_rate)} tổng thu thập`} tone="muted" />
        <LinkCard to="/admin/pipeline" label="Đã lọc bỏ / lỗi" value={num(filtered)} delta={`${pct(filteredRate)} · spam, tin tìm phòng, quá hạn, lỗi`} tone="muted" />
      </div>

      {mod && (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <ShortcutTile to="/admin/kiem-duyet?tab=ai" icon={ShieldAlert} tone="danger" label="AI cảnh báo rủi ro" value={num(mod.ai_flagged)} hint={`${num(mod.queue)} tin đang chờ kiểm duyệt`} />
          <ShortcutTile to="/admin/bao-cao?status=new" icon={Flag} tone="warning" label="Báo cáo mới" value={num(mod.reports_new)} hint={`${num(mod.reported_listings)} tin đang bị báo cáo`} />
          <ShortcutTile to="/admin/kiem-duyet?tab=pending" icon={ClipboardCheck} tone="primary" label="Tin chờ duyệt" value={num(mod.pending)} hint="Tin chủ trọ đăng trên hệ thống" />
          <ShortcutTile to="/admin/database" icon={HardDrive} tone="muted" label="Database của dự án" value={num(mod.high_risk)} hint="tin rủi ro cao đang bị ẩn khỏi tìm kiếm" />
        </div>
      )}

      {p && (
        <Card className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-h4">
              {p.scope === "run" || !p.scope
                ? `Luồng xử lý dữ liệu · lượt chạy ${new Date(p.started_at).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" })}`
                : `Luồng xử lý dữ liệu · ${p.window_hours ?? 24} giờ qua`}
            </h2>
            <div className="flex flex-wrap items-center gap-2">
              {p.scope === "24h" ? (
                <Badge tone={p.status === "success" ? "Success" : p.status === "idle" ? "Neutral" : "Warning"}>
                  {num(p.runs ?? 0)} lượt chạy{p.last_run_at ? ` · lần cuối ${timeAgo(p.last_run_at)}` : ""}
                </Badge>
              ) : (
                p.duration_s != null && <Badge tone={p.status === "success" ? "Success" : "Warning"}>Hoàn tất trong {Math.floor(p.duration_s / 60)} phút {p.duration_s % 60} giây</Badge>
              )}
              <Button variant="secondary" to="/admin/live-system" iconRight={<ArrowRight className="h-4 w-4" />}>Live System (n8n)</Button>
              <Button variant="ghost" to="/admin/pipeline" iconRight={<ArrowRight className="h-4 w-4" />}>Chi tiết pipeline</Button>
            </div>
          </div>
          <PipelineFlow p={p} />
        </Card>
      )}

      {/* Tách riêng 2 bên: 1 bên Website cho thuê, 1 bên Group Facebook AI Crawl 24/7 */}
      <div className="grid gap-6 xl:grid-cols-2">
        <Card pad="p-6" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <IconBox icon={Globe} tone="primary" size={36} />
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="text-h4">Nguồn Website Cho Thuê</h2>
                  <Badge tone="Info">{enabledWebCount}/{webSources.length} đang bật</Badge>
                </div>
                <p className="caption">Cổng thông tin BĐS & nhà trọ Đà Nẵng (Scrapy / REST API)</p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <Button variant="secondary" icon={<Play className="h-3.5 w-3.5" />} loading={run.isPending} disabled={!enabledWebCount} onClick={() => run.mutate("web")}>
                Chạy Website
              </Button>
              <Button variant="ghost" to="/admin/nguon?tab=website">Quản lý</Button>
            </div>
          </div>
          <div className="max-h-[420px] overflow-y-auto">
            <Table head={["Website", "Trạng thái", "Chạy cuối", "Đang lưu DB", "Mới 24h", "Bật"]}>
              {webSources.map((s) => {
                const [l, t] = SRC_STATUS[s.status] ?? SRC_STATUS.ok;
                const domain = sourceDomainLabel(s.start_url);
                const new24 = s.new_24h ?? 0;
                const inDb = s.active_listings ?? 0;
                return (
                  <tr key={s.id}>
                    <td className="px-4 py-3">
                      <div className="font-semibold">{s.name}</div>
                      {domain ? <div className="caption text-ink-3">{domain}</div> : null}
                    </td>
                    <td className="px-4"><Badge tone={t} dot>{l}</Badge></td>
                    <td className="px-4 text-ink-2">{s.last_run_at ? timeAgo(s.last_run_at) : "Chưa chạy"}</td>
                    <td className="px-4 font-semibold">{num(inDb)}</td>
                    <td className="px-4" title={`24h qua: +${num(new24)} · Lượt cuối: +${num(s.last_new)} · Tỷ lệ lỗi: ${s.error_rate}%`}>
                      {new24 > 0 ? <span className="font-semibold text-success">+{num(new24)}</span> : <span className="text-ink-3">{num(s.last_new)}</span>}
                    </td>
                    <td className="px-4"><Toggle checked={s.enabled} onChange={(v) => toggle.mutate({ id: s.id, enabled: v })} label={`Bật ${s.name}`} /></td>
                  </tr>
                );
              })}
            </Table>
          </div>
        </Card>

        <Card pad="p-6" className="space-y-4 border-violet/40">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <IconBox icon={Sparkles} tone="violet" size={36} />
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="text-h4">Nguồn Group FB · AI Crawl 24/7</h2>
                  <Badge tone={enabledFbCount ? "Success" : "Neutral"} dot>{enabledFbCount}/{fbSources.length} đang bật</Badge>
                </div>
                <p className="caption">Playwright CHRONOLOGICAL + ML CPU lọc tin tìm phòng & spam</p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <Button icon={<Sparkles className="h-3.5 w-3.5" />} loading={run.isPending} disabled={!enabledFbCount} onClick={() => run.mutate("fb")}>
                Chạy AI Bot FB
              </Button>
              <Button variant="ghost" to="/admin/fb-groups">Group theo Cookie</Button>
              <Button variant="ghost" to="/admin/nguon?tab=fb_group">Cấu hình Bot</Button>
            </div>
          </div>
          <div className="max-h-[420px] overflow-y-auto">
            <Table head={["Group Facebook Đà Nẵng", "Trạng thái", "Quét cuối", "Đang lưu DB", "Mới 24h", "24/7"]}>
              {fbSources.map((s) => {
                const [l, t] = SRC_STATUS[s.status] ?? SRC_STATUS.ok;
                const new24 = s.new_24h ?? 0;
                const inDb = Math.max(s.active_listings ?? 0, s.total_new ?? 0);
                return (
                  <tr key={s.id}>
                    <td className="px-4 py-3">
                      <div className="font-semibold">{s.name}</div>
                      {(s.group_id || (s.posts_crawled ?? 0) > 0) ? (
                        <div className="caption text-ink-3">
                          {s.group_id ? `groups/${s.group_id}` : ""}
                          {s.group_id && (s.posts_crawled ?? 0) > 0 ? " · " : ""}
                          {(s.posts_crawled ?? 0) > 0 ? `đã quét ${num(s.posts_crawled)} bài` : ""}
                        </div>
                      ) : null}
                    </td>
                    <td className="px-4"><Badge tone={t} dot>{l}</Badge></td>
                    <td className="px-4 text-ink-2">{s.last_run_at ? timeAgo(s.last_run_at) : "Chưa quét"}</td>
                    <td className="px-4 font-semibold">{num(inDb)}</td>
                    <td className="px-4" title={`24h qua: +${num(new24)} · Lượt cuối: +${num(s.last_new)}`}>
                      {new24 > 0 ? <span className="font-semibold text-success">+{num(new24)}</span> : <span className="text-ink-3">{num(s.last_new)}</span>}
                    </td>
                    <td className="px-4"><Toggle checked={s.enabled} onChange={(v) => toggle.mutate({ id: s.id, enabled: v })} label={`Bật ${s.name}`} /></td>
                  </tr>
                );
              })}
            </Table>
          </div>
        </Card>
      </div>

      <Card className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-h4"><Sparkles className="h-5 w-5 text-violet" /> Hiệu năng AI Hybrid & Sử dụng mô hình</div>
          <Badge tone="Neutral">{data.services.llm_model}</Badge>
        </div>
        <div className="grid gap-6 lg:grid-cols-3">
          <div className="space-y-2">
            {data.llm_usage.length === 0 ? (
              <p className="text-sm text-ink-2">Đang vận hành bằng mô hình ML CPU cục bộ (LinearSVC + RandomForest) · chi phí 0đ/tin.</p>
            ) : (
              data.llm_usage.map((u, i) => (
                <div key={u.task + u.model} className="space-y-1.5">
                  <div className="flex justify-between text-sm"><span className="text-ink-2">{u.model} · {u.task === "extract" ? "trích xuất tin" : u.task === "query" ? "hiểu truy vấn" : "tóm tắt"}</span><span className="font-semibold">{num(u.calls)}</span></div>
                  <Bar value={(u.calls / Math.max(...data.llm_usage.map((x) => x.calls))) * 100} tone={i === 0 ? "violet" : "primary"} />
                </div>
              ))
            )}
          </div>
          <div className="space-y-2">
            {[["Độ chính xác trích xuất (F1)", String(data.eval.f1).replace(".", ","), "text-success"], ["Đầu ra đúng định dạng JSON", `${String(data.eval.json_valid).replace(".", ",")}%`, "text-success"], ["Thời gian phản hồi tìm kiếm", `${String(data.eval.search_latency_s).replace(".", ",")} giây`, ""]].map(([l, v, c]) => (
              <div key={l} className="flex justify-between text-sm"><span className="text-ink-2">{l}</span><span className={`font-semibold ${c}`}>{v}</span></div>
            ))}
          </div>
          <div className="space-y-2">
            <div className="space-y-2 rounded-md bg-muted p-3">
              <div className="flex justify-between text-[13px] font-semibold"><span>Ngân sách AI tháng này</span><span className="text-primary-700">{(data.budget.used / 1e6).toFixed(2).replace(".", ",")} / {data.budget.monthly / 1e6} triệu</span></div>
              <Bar value={(data.budget.used / data.budget.monthly) * 100} tone="accent" />
              <div className="caption">Chi phí hôm nay {fullVnd(k.ai_cost_today)} · ≈ {k.ai_cost_per_listing}đ mỗi tin mới</div>
            </div>
            <div className="flex items-center gap-2 text-xs text-ink-3"><Check className="h-4 w-4 text-success" /> Hàng đợi: {data.services.queue === "redis" ? "Celery + Redis" : "chạy đồng bộ (chế độ demo)"}</div>
          </div>
        </div>
      </Card>
    </DashboardLayout>
  );
}
