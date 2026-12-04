import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database as DbIcon, HardDrive, Layers, RefreshCw, Search, Server, Sparkles, Wrench } from "lucide-react";
import { useMemo, useState } from "react";
import { Bar as RBar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DashboardLayout, Table } from "../../components/Dashboard";
import { Badge, Bar, Button, Card, Chip, Spinner, StatCard, useToast } from "../../components/ui";
import { api } from "../../lib/api";
import { col } from "../../lib/colors";
import { num } from "../../lib/format";

type TableStat = {
  name: string;
  category: string;
  description: string;
  row_count: number;
  data_bytes: number;
  index_bytes: number;
  total_bytes: number;
  share_pct: number;
};

type DatabaseOverview = {
  engine: {
    kind: "postgresql" | "sqlite";
    version: string;
    database_name: string;
    max_post_age_days: number;
    measured_at: string;
    upload_dir: string;
  };
  storage: {
    db_size_bytes: number;
    data_bytes: number;
    index_bytes: number;
    uploads_bytes: number;
    uploads_files: number;
    total_with_uploads_bytes: number;
    target_bytes: number;
    target_pct: number;
  };
  listings_summary: {
    active: number;
    hidden: number;
    pending: number;
    rented: number;
    total: number;
    min_posted_at: string | null;
    max_posted_at: string | null;
    source_links: number;
    extraction_issues: number;
  };
  media_summary: {
    blob_count: number;
    blob_raw_bytes: number;
    avg_blob_bytes: number;
    snapshot_count: number;
    snapshot_gzip_bytes: number;
    price_history_count: number;
    ml_corpus_count: number;
  };
  crawler_summary: {
    sources_total: number;
    website_sources: number;
    fb_group_sources: number;
    runs_total: number;
    runs_by_status: Record<string, number>;
  };
  districts: { district: string; count: number }[];
  tables: TableStat[];
};

const CATEGORIES = [
  { key: "all", label: "Tất cả bảng" },
  { key: "tin & ảnh", label: "Tin & Ảnh" },
  { key: "crawler", label: "Crawler & Snapshot" },
  { key: "ai & ml", label: "AI & ML" },
  { key: "người dùng & hệ thống", label: "Người dùng & Hệ thống" },
] as const;

const CAT_TONE: Record<string, "Accent" | "Info" | "Violet" | "Neutral"> = {
  "tin & ảnh": "Accent",
  crawler: "Info",
  "ai & ml": "Violet",
  "người dùng & hệ thống": "Neutral",
};

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  const decimals = idx >= 3 ? 2 : idx >= 1 ? 1 : 0;
  return `${value.toFixed(decimals).replace(".", ",")} ${units[idx]}`;
}

function formatDate(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatShortDate(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleDateString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  });
}

export default function AdminDatabase() {
  const qc = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState<string>("all");

  const { data, isFetching, refetch } = useQuery<DatabaseOverview>({
    queryKey: ["ad-database"],
    queryFn: () => api("/admin/database"),
  });

  const maintain = useMutation({
    mutationFn: () => api<{ ok: boolean; archived: number; reaped: number; analyzed: boolean }>("/admin/database/maintenance", { method: "POST" }),
    onSuccess: (res) => {
      toast(`Đã đồng bộ DB: ẩn ${res.archived} tin quá hạn, dọn ${res.reaped} tác vụ treo${res.analyzed ? ", đã ANALYZE" : ""}`);
      qc.invalidateQueries({ queryKey: ["ad-database"] });
    },
    onError: (err: Error) => toast(err.message || "Không thể bảo trì database", "danger"),
  });

  const tables = data?.tables ?? [];
  const totalRows = useMemo(() => tables.reduce((acc, t) => acc + t.row_count, 0), [tables]);

  const filteredTables = useMemo(() => {
    const q = search.trim().toLowerCase();
    return tables.filter((t) => {
      if (category !== "all" && t.category !== category) return false;
      if (!q) return true;
      return t.name.toLowerCase().includes(q) || t.description.toLowerCase().includes(q);
    });
  }, [tables, search, category]);

  const topChartTables = useMemo(
    () =>
      tables.slice(0, 6).map((t) => ({
        name: t.name,
        dataMb: Number((t.data_bytes / (1024 * 1024)).toFixed(2)),
        indexMb: Number((t.index_bytes / (1024 * 1024)).toFixed(2)),
      })),
    [tables],
  );

  if (!data) {
    return (
      <DashboardLayout role="admin" title="Database của dự án">
        <Spinner />
      </DashboardLayout>
    );
  }

  const { engine, storage, listings_summary: ls, media_summary: ms, crawler_summary: cs, districts } = data;
  const maxDistrict = districts[0]?.count || 1;
  const engineLabel = engine.kind === "postgresql" ? "PostgreSQL" : "SQLite";
  const remainingBytes = Math.max(0, storage.target_bytes - storage.db_size_bytes);

  const actionButtons = (
    <div className="flex flex-wrap items-center gap-2">
      <Button variant="secondary" loading={isFetching} onClick={() => refetch()}>
        <RefreshCw className="h-4 w-4" /> Làm mới số liệu
      </Button>
      <Button variant="primary" loading={maintain.isPending} onClick={() => maintain.mutate()}>
        <Wrench className="h-4 w-4" /> Lọc tin &gt;{engine.max_post_age_days} ngày + ANALYZE
      </Button>
    </div>
  );

  return (
    <DashboardLayout
      role="admin"
      title="Database của dự án"
      sub={`${engineLabel} ${engine.version} · DB "${engine.database_name}" · ${num(tables.length)} bảng · đo lúc ${formatDate(engine.measured_at)}`}
      right={actionButtons}
    >
      {/* 4 KPI tổng quan dung lượng & bản ghi */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Tổng dung lượng Database"
          value={formatBytes(storage.db_size_bytes)}
          delta={`${storage.target_pct.toFixed(1).replace(".", ",")}% / mục tiêu ${formatBytes(storage.target_bytes)}`}
          tone={storage.target_pct >= 80 ? "success" : "muted"}
        />
        <StatCard
          label="Kho ảnh phòng (BYTEA)"
          value={formatBytes(ms.blob_raw_bytes)}
          delta={`${num(ms.blob_count)} ảnh · TB ${formatBytes(ms.avg_blob_bytes)}/ảnh`}
          tone="success"
        />
        <StatCard
          label="Tổng bản ghi toàn hệ thống"
          value={num(totalRows)}
          delta={`${num(ls.active)} tin hiển thị / ${num(ls.total)} tổng tin`}
          tone="muted"
        />
        <StatCard
          label="Index + Snapshot + Upload"
          value={formatBytes(storage.index_bytes + ms.snapshot_gzip_bytes + storage.uploads_bytes)}
          delta={`Index ${formatBytes(storage.index_bytes)} · ${num(ms.snapshot_count)} snapshot`}
          tone="muted"
        />
      </div>

      {/* Tiến độ dung lượng 5 GB + Biểu đồ top bảng */}
      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="space-y-5 lg:col-span-2">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-h4">
                <HardDrive className="h-5 w-5 text-primary" /> Mức sử dụng & Mục tiêu 5 GB
              </h2>
              <p className="mt-1 text-xs text-ink-3">Đo trực tiếp từ pg_database_size và dung lượng từng bảng trên đĩa</p>
            </div>
            <Badge tone={storage.target_pct >= 80 ? "Success" : "Info"}>{storage.target_pct.toFixed(1).replace(".", ",")}%</Badge>
          </div>

          <div className="space-y-2">
            <div className="flex justify-between text-sm font-medium">
              <span>Đã dùng: {formatBytes(storage.db_size_bytes)}</span>
              <span className="text-ink-3">Còn {formatBytes(remainingBytes)} tới 5,00 GB</span>
            </div>
            <Bar value={storage.target_pct} tone={storage.target_pct >= 80 ? "success" : "primary"} height={10} />
          </div>

          <div className="divide-y divide-line rounded-lg border border-line bg-muted/40 text-sm">
            {[
              ["Dữ liệu bảng (Heap + TOAST)", formatBytes(storage.data_bytes)],
              ["Chỉ mục tìm kiếm (B-Tree / GIN)", formatBytes(storage.index_bytes)],
              ["Snapshot HTML/JSON nén gzip", `${formatBytes(ms.snapshot_gzip_bytes)} (${num(ms.snapshot_count)} bản)`],
              ["Tệp upload ảnh cục bộ (/uploads)", `${formatBytes(storage.uploads_bytes)} (${num(storage.uploads_files)} file)`],
              ["Tổng DB + Upload thực tế", formatBytes(storage.total_with_uploads_bytes)],
            ].map(([label, val]) => (
              <div key={label} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                <span className="text-ink-2">{label}</span>
                <span className="font-semibold tabular-nums">{val}</span>
              </div>
            ))}
          </div>
        </Card>

        <Card className="space-y-4 lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="flex items-center gap-2 text-h4">
                <Layers className="h-5 w-5 text-violet" /> Top bảng chiếm dung lượng (MB)
              </h2>
              <p className="mt-1 text-xs text-ink-3">So sánh kích thước dữ liệu bảng (Heap/TOAST) và Index của 6 bảng lớn nhất</p>
            </div>
            <div className="flex gap-4 text-xs text-ink-2">
              <span className="flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-sm" style={{ background: col("primary") }} /> Dữ liệu bảng
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-sm" style={{ background: col("violet") }} /> Index
              </span>
            </div>
          </div>
          <div className="h-64" role="img" aria-label="Biểu đồ dung lượng dữ liệu và chỉ mục của 6 bảng lớn nhất tính bằng MB">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={topChartTables} layout="vertical" margin={{ left: 16, right: 16, top: 4, bottom: 4 }}>
                <XAxis type="number" tick={{ fontSize: 11, fill: "rgb(var(--ink-3))" }} axisLine={false} tickLine={false} unit=" MB" />
                <YAxis type="category" dataKey="name" width={150} tick={{ fontSize: 12, fill: "rgb(var(--ink-2))" }} axisLine={false} tickLine={false} />
                <Tooltip
                  formatter={(value: number, name: string) => [`${value.toFixed(2).replace(".", ",")} MB`, name === "dataMb" ? "Dữ liệu bảng" : "Index"]}
                  contentStyle={{ borderRadius: 12, border: "1px solid rgb(var(--line))" }}
                />
                <RBar dataKey="dataMb" stackId="size" fill={col("primary")} radius={[0, 0, 0, 0]} />
                <RBar dataKey="indexMb" stackId="size" fill={col("violet")} radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Card>
      </div>

      {/* 3 thẻ thông tin chi tiết Engine, Nghiệp vụ Crawler/AI và Phân bổ quận */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="space-y-4">
          <h2 className="flex items-center gap-2 text-h4">
            <Server className="h-5 w-5 text-primary" /> Thông số Engine & Hệ thống
          </h2>
          <dl className="divide-y divide-line text-sm">
            {[
              ["Hệ quản trị", engineLabel],
              ["Phiên bản Engine", engine.version],
              ["Tên Database", engine.database_name],
              ["Tổng số bảng", `${num(tables.length)} bảng`],
              ["Lọc tin tươi tối đa", `${engine.max_post_age_days} ngày gần nhất`],
              ["Thư mục Upload", engine.upload_dir],
            ].map(([k, v]) => (
              <div key={k} className="flex items-start justify-between gap-3 py-2.5">
                <dt className="shrink-0 text-ink-3">{k}</dt>
                <dd className="break-all text-right font-medium text-ink">{v}</dd>
              </div>
            ))}
          </dl>
        </Card>

        <Card className="space-y-4">
          <h2 className="flex items-center gap-2 text-h4">
            <Sparkles className="h-5 w-5 text-violet" /> Dữ liệu Thu thập & AI/ML
          </h2>
          <dl className="divide-y divide-line text-sm">
            {[
              ["Tin hiển thị (≤30 ngày)", `${num(ls.active)} tin`],
              ["Ẩn / đã thuê / chờ duyệt", `${num(ls.hidden)} ẩn · ${num(ls.rented)} thuê · ${num(ls.pending)} chờ`],
              ["Khoảng thời gian tin đăng", `${formatShortDate(ls.min_posted_at)} – ${formatShortDate(ls.max_posted_at)}`],
              [`Nguồn thu thập (${num(cs.sources_total)})`, `${num(cs.website_sources)} Web/API · ${num(cs.fb_group_sources)} FB`],
              ["Đa nguồn & lịch sử giá", `${num(ls.source_links)} link · ${num(ms.price_history_count)} mốc`],
              ["Corpus ML & lỗi tách tin", `${num(ms.ml_corpus_count)} ML · ${num(ls.extraction_issues)} lỗi`],
            ].map(([k, v]) => (
              <div key={k} className="flex items-start justify-between gap-3 py-2.5">
                <dt className="shrink-0 text-ink-3">{k}</dt>
                <dd className="text-right font-medium text-ink">{v}</dd>
              </div>
            ))}
          </dl>
        </Card>

        <Card className="space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-2 text-h4">
              <DbIcon className="h-5 w-5 text-success" /> Phân bổ tin theo Quận/Huyện
            </h2>
            <span className="shrink-0 whitespace-nowrap text-xs text-ink-3">Top {districts.length} khu vực</span>
          </div>
          {districts.length === 0 ? (
            <p className="py-8 text-center text-sm text-ink-3">Chưa có tin đăng đang hoạt động.</p>
          ) : (
            <div className="space-y-3">
              {districts.map((d) => (
                <div key={d.district} className="space-y-1">
                  <div className="flex justify-between text-xs font-medium">
                    <span className="text-ink-2">{d.district}</span>
                    <span className="tabular-nums font-semibold">{num(d.count)} tin</span>
                  </div>
                  <Bar value={(d.count / maxDistrict) * 100} tone="primary" height={6} />
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      {/* Bảng chi tiết từng table trong Database */}
      <Card className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-h4">Chi tiết toàn bộ các bảng trong Database ({num(filteredTables.length)}/{num(tables.length)})</h2>
            <p className="mt-1 text-xs text-ink-3">Số bản ghi được đếm trực tiếp (SELECT COUNT(*)), kích thước gồm Heap/TOAST và toàn bộ Index</p>
          </div>
          <label className="relative w-full sm:w-72">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Tìm tên bảng hoặc mô tả..."
              aria-label="Tìm bảng dữ liệu"
              className="h-10 w-full rounded-md border border-line bg-surface pl-9 pr-3 text-sm text-ink placeholder:text-ink-3 focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/15"
            />
          </label>
        </div>

        <div className="flex flex-wrap gap-2">
          {CATEGORIES.map((c) => (
            <Chip key={c.key} state={category === c.key ? "selected" : "default"} onClick={() => setCategory(c.key)}>
              {c.label}
            </Chip>
          ))}
        </div>

        <Table head={["Tên bảng & Mô tả", "Nhóm", "Số bản ghi", "Dữ liệu bảng", "Index", "Tổng dung lượng", "Tỷ trọng"]}>
          {filteredTables.map((t) => (
            <tr key={t.name} className="hover:bg-muted/40">
              <td className="px-4 py-3">
                <div className="font-mono text-[13px] font-semibold text-ink">{t.name}</div>
                <div className="text-xs text-ink-3">{t.description}</div>
              </td>
              <td className="px-4 py-3 whitespace-nowrap">
                <Badge tone={CAT_TONE[t.category] || "Neutral"}>{t.category}</Badge>
              </td>
              <td className="px-4 py-3 whitespace-nowrap font-medium tabular-nums">{num(t.row_count)}</td>
              <td className="px-4 py-3 whitespace-nowrap tabular-nums text-ink-2">{formatBytes(t.data_bytes)}</td>
              <td className="px-4 py-3 whitespace-nowrap tabular-nums text-ink-2">{formatBytes(t.index_bytes)}</td>
              <td className="px-4 py-3 whitespace-nowrap font-semibold tabular-nums text-ink">{formatBytes(t.total_bytes)}</td>
              <td className="px-4 py-3">
                <div className="flex min-w-[110px] items-center gap-2">
                  <Bar value={t.share_pct} tone={t.share_pct >= 20 ? "primary" : "violet"} height={6} />
                  <span className="w-12 text-right text-xs tabular-nums text-ink-2">{t.share_pct.toFixed(1).replace(".", ",")}%</span>
                </div>
              </td>
            </tr>
          ))}
          {filteredTables.length === 0 && (
            <tr>
              <td colSpan={7} className="px-4 py-8 text-center text-sm text-ink-3">
                Không tìm thấy bảng nào khớp từ khóa “{search}”.
              </td>
            </tr>
          )}
        </Table>
      </Card>
    </DashboardLayout>
  );
}
