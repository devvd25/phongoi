import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { DashboardLayout, Table } from "../../components/Dashboard";
import { Badge, Bar, Button, Card, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { num, timeAgo } from "../../lib/format";
import { offServices, PipelineFlow, type CrawlBucket, type CrawlWindow, type PipelineRun, type ServiceStatus } from "./Overview";

type RecentRun = {
  id: number;
  source_id: number;
  source_name: string;
  source_group: "website" | "fb_group";
  started_at: string;
  duration_s: number | null;
  status: string;
  collected: number;
  new: number;
  dup: number;
  filtered: number;
  errors: number;
  message: string;
};

type PipelineResponse = {
  services?: ServiceStatus;
  window?: CrawlWindow;
  funnel?: PipelineRun;
  recent_runs?: RecentRun[];
  latest: PipelineRun | null;
  evaluated_listings?: number;
  field_accuracy: { field: string; f1: number; count?: number; total?: number }[];
  prompt_versions: { name: string; f1: number; cost: number; json_valid: number; calls?: number; current: boolean }[];
  runs: (PipelineRun & { id: number; collected: number; valid: number })[];
  issues: { id: number; snippet: string; reason: string; created_at?: string | null; payload: Record<string, unknown> }[];
};

const RUN_STATUS: Record<string, [string, "Success" | "Warning" | "Danger" | "Info"]> = {
  success: ["Hoàn tất", "Success"],
  partial: ["Lỗi một phần", "Warning"],
  error: ["Lỗi", "Danger"],
  running: ["Đang chạy", "Info"],
};
const duration = (s: number | null) => (s != null ? `${Math.floor(s / 60)} phút ${s % 60} giây` : "—");

function GroupRow({ label, b }: { label: string; b: CrawlBucket }) {
  return (
    <tr>
      <td className="px-4 py-3 font-semibold">{label}</td>
      <td className="px-4">{num(b.runs)}</td>
      <td className="px-4">{num(b.collected)}</td>
      <td className="px-4 text-success">{num(b.new)}</td>
      <td className="px-4">{num(b.dup)}</td>
      <td className="px-4 text-ink-2">{num(b.filtered + b.errors)}</td>
    </tr>
  );
}

export default function AdminPipeline() {
  const { data } = useQuery<PipelineResponse>({
    queryKey: ["ad-pipe"],
    queryFn: () => api("/admin/pipeline"),
    refetchInterval: 8_000,
  });
  const [json, setJson] = useState<number | null>(null);
  if (!data) return <DashboardLayout role="admin" title="Pipeline dữ liệu"><Spinner /></DashboardLayout>;
  const avg = data.field_accuracy.reduce((sum, item) => sum + item.f1, 0) / Math.max(1, data.field_accuracy.length);
  const flow = data.funnel ?? data.latest;
  const off = data.services ? offServices(data.services) : [];
  const win = data.window;

  return (
    <DashboardLayout
      role="admin"
      title="Pipeline dữ liệu"
      sub={`Thu thập · làm sạch · trích xuất · gộp trùng · chấm rủi ro · đánh chỉ mục${off.length ? ` · ${off.join(", ")} đang tắt` : ""}`}
      right={
        <>
          <Badge tone="Success" dot>Realtime · tự làm mới 8s</Badge>
          <Button variant="secondary" to="/admin">Về Tổng quan</Button>
        </>
      }
    >
      {flow && (
        <Card className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-h4">{flow.scope === "24h" ? `Luồng xử lý · ${flow.window_hours ?? 24} giờ qua (cùng số với Tổng quan)` : "Luồng xử lý · lượt chạy gần nhất"}</h2>
            {flow.scope === "24h" && <Badge tone="Neutral">{num(flow.runs ?? 0)} lượt chạy{flow.last_run_at ? ` · lần cuối ${timeAgo(flow.last_run_at)}` : ""}</Badge>}
          </div>
          <PipelineFlow p={flow} />
          {win && (
            <Table head={["Nhóm nguồn", "Lượt chạy", "Thu thập", "Tin mới", "Trùng đã gộp", "Đã lọc / lỗi"]}>
              <GroupRow label="Website cho thuê" b={win.by_group.website} />
              <GroupRow label="Group Facebook" b={win.by_group.fb_group} />
              <GroupRow label="Tổng 24 giờ" b={win} />
            </Table>
          )}
        </Card>
      )}
      <div className="grid gap-6 xl:grid-cols-[1fr_500px]">
        <Card className="space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-h4">Tỷ lệ bóc tách thực tế theo trường</h2>
            <Badge tone="Success">Trung bình {(avg * 100).toFixed(1).replace(".", ",")}%</Badge>
          </div>
          {data.field_accuracy.map((x) => (
            <div key={x.field} className="grid grid-cols-[165px_1fr_110px] items-center gap-4 text-sm">
              <span>{x.field}</span>
              <Bar value={x.f1 * 100} tone={x.f1 >= 0.85 ? "success" : x.f1 >= 0.5 ? "primary" : "warning"} height={10} />
              <span className="text-right font-semibold">
                {(x.f1 * 100).toFixed(1).replace(".", ",")}%
                {x.count != null ? <span className="ml-1 text-xs font-normal text-ink-3">({num(x.count)})</span> : null}
              </span>
            </div>
          ))}
          <p className="caption">
            {data.evaluated_listings != null
              ? `Đếm trực tiếp thời gian thực trên ${num(data.evaluated_listings)} phòng đang hoạt động trong cơ sở dữ liệu.`
              : "Thống kê trực tiếp trên dữ liệu hiện hành."}
          </p>
        </Card>
        <Card pad="p-6">
          <h2 className="mb-4 text-h4">Hiệu năng các tầng xử lý AI & Luật thực tế</h2>
          <Table head={["Tầng xử lý", "Lượt xử lý", "Chi phí/tin", "JSON hợp lệ"]}>
            {data.prompt_versions.map((v) => (
              <tr key={v.name}>
                <td className="px-4 py-3">
                  <div className="font-semibold">{v.name}</div>
                  {v.current ? <Badge tone="Violet">Đang bật</Badge> : <Badge tone="Neutral">Dự phòng / Lịch sử</Badge>}
                </td>
                <td className="px-4 font-semibold">{v.calls != null ? num(v.calls) : "—"}</td>
                <td className="px-4">{v.cost}đ</td>
                <td className="px-4 text-success font-semibold">{String(v.json_valid).replace(".", ",")}%</td>
              </tr>
            ))}
          </Table>
        </Card>
      </div>
      <Card pad="p-6">
        <h2 className="mb-4 text-h4">Các lượt thu thập gần nhất</h2>
        {data.recent_runs ? (
          <Table head={["Lượt", "Nguồn", "Bắt đầu", "Thời lượng", "Thu thập", "Mới", "Trùng", "Lọc / lỗi", "Trạng thái"]}>
            {data.recent_runs.map((r) => {
              const [label, tone] = RUN_STATUS[r.status] ?? RUN_STATUS.partial;
              return (
                <tr key={r.id}>
                  <td className="px-4 py-3 font-semibold">#{r.id}</td>
                  <td className="max-w-[240px] truncate px-4">
                    <Link to={`/admin/nguon?tab=${r.source_group}&source=${r.source_id}`} className="font-semibold text-primary-700 hover:underline" title={r.message || r.source_name}>{r.source_name}</Link>
                  </td>
                  <td className="px-4">{new Date(r.started_at).toLocaleString("vi-VN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" })}</td>
                  <td className="px-4 text-ink-2">{duration(r.duration_s)}</td>
                  <td className="px-4">{num(r.collected)}</td>
                  <td className="px-4 text-success">{num(r.new)}</td>
                  <td className="px-4">{num(r.dup)}</td>
                  <td className="px-4 text-ink-2">{num(r.filtered + r.errors)}</td>
                  <td className="px-4"><Badge tone={tone} dot>{label}</Badge></td>
                </tr>
              );
            })}
          </Table>
        ) : (
          <Table head={["Lượt", "Bắt đầu", "Thời lượng", "Thu thập", "Hợp lệ", "Trạng thái"]}>
            {data.runs.map((r) => (
              <tr key={r.id}>
                <td className="px-4 py-3 font-semibold">#{r.id}</td>
                <td className="px-4">{new Date(r.started_at).toLocaleString("vi-VN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" })}</td>
                <td className="px-4 text-ink-2">{duration(r.duration_s ?? null)}</td>
                <td className="px-4">{num(r.collected)}</td><td className="px-4">{num(r.valid)}</td>
                <td className="px-4"><Badge tone={(RUN_STATUS[r.status] ?? RUN_STATUS.partial)[1]} dot>{(RUN_STATUS[r.status] ?? RUN_STATUS.partial)[0]}</Badge></td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
      <Card className="space-y-3">
        <h2 className="text-h4">Tin không trích xuất được · cần xem lại</h2>
        {data.issues.map((i) => (
          <div key={i.id} className="space-y-2 rounded-md bg-muted px-4 py-3">
            <div className="flex flex-wrap items-center gap-4">
              <span className="min-w-0 flex-1 text-sm text-ink-2">“{i.snippet}”</span>
              {i.created_at ? <span className="caption text-ink-3">{timeAgo(i.created_at)}</span> : null}
              <Badge tone="Warning">{i.reason}</Badge>
              <Button variant="ghost" onClick={() => setJson(json === i.id ? null : i.id)}>{json === i.id ? "Ẩn JSON" : "Xem JSON"}</Button>
            </div>
            {json === i.id && <pre className="overflow-x-auto rounded-md bg-surface p-3 text-xs">{JSON.stringify(i.payload, null, 2)}</pre>}
          </div>
        ))}
      </Card>
    </DashboardLayout>
  );
}
