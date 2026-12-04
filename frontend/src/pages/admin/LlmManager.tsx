import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  CheckCircle2,
  Clock,
  Cpu,
  Gauge,
  Play,
  RefreshCw,
  Server,
  ShieldCheck,
  Sliders,
  Sparkles,
} from "lucide-react";
import { useState } from "react";
import { Bar as RBar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DashboardLayout, Table } from "../../components/Dashboard";
import {
  Badge,
  Bar,
  Button,
  Card,
  Field,
  IconBox,
  Spinner,
  StatCard,
  TextArea,
  useToast,
} from "../../components/ui";
import { api } from "../../lib/api";
import { col } from "../../lib/colors";
import { num } from "../../lib/format";

type GatewayAccount = {
  id: string;
  label: string;
  ok: boolean;
  assigned: boolean;
  enabled: boolean;
  has_proxy: boolean;
  use_count: number;
  expires_at: string | null;
};

type RecentCall = {
  created_at: string;
  model: string;
  status: number;
  latency_ms: number;
  prompt_preview: string;
  error: string | null;
};

type LlmOverview = {
  provider: {
    online: boolean;
    provider_key: string;
    provider_label: string;
    model: string;
    active_label: string;
    base_url: string;
    fallback_label: string;
    keys_count: number;
    keys_available: number;
  };
  quota: {
    total_tokens: number;
    used_tokens: number;
    system_tokens: number;
    system_calls: number;
    manual_offset_tokens: number;
    remaining_tokens: number;
    used_pct: number;
    remaining_pct: number;
    alert_pct: number;
    tokens_today: number;
    calls_today: number;
    tokens_30d: number;
    calls_30d: number;
    avg_tokens_per_call: number;
    estimated_calls_left: number;
    plan_label: string;
  };
  gateway: {
    reachable: boolean;
    engine_backend: string | null;
    accounts_total: number;
    accounts_online: number;
    accounts: GatewayAccount[];
    stats_24h: {
      total_calls: number;
      ok_calls: number;
      fail_calls: number;
      success_rate: number;
      avg_latency_ms: number;
    };
    recent_calls: RecentCall[];
  };
  by_task: {
    task: string;
    label: string;
    model: string;
    calls: number;
    tokens: number;
    share_pct: number;
  }[];
  daily: {
    date: string;
    label: string;
    tokens: number;
    calls: number;
    extract: number;
    query: number;
    other: number;
  }[];
};

type LiveTestResult = {
  ok: boolean;
  model: string;
  latency_ms: number;
  result: Record<string, unknown> | null;
  fallback_used: boolean;
};

function formatCompactTokens(n: number): string {
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(2).replace(".", ",")} tỷ`;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2).replace(".", ",")} triệu`;
  return num(n);
}

function formatDateTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function AdminLlmManager() {
  const qc = useQueryClient();
  const toast = useToast();

  const { data, isFetching, refetch } = useQuery<LlmOverview>({
    queryKey: ["admin-llm"],
    queryFn: () => api("/admin/llm"),
    refetchInterval: 20_000,
  });

  const [editingQuota, setEditingQuota] = useState(false);
  const [planLabel, setPlanLabel] = useState("");
  const [totalTokens, setTotalTokens] = useState("");
  const [offsetTokens, setOffsetTokens] = useState("");
  const [alertPct, setAlertPct] = useState("");

  const [samplePrompt, setSamplePrompt] = useState(
    "Cho thuê phòng trọ mới xây Hòa Khánh Bắc, Liên Chiểu 2tr6/tháng, 24m2, có gác lửng, máy lạnh và giờ tự do. LH chính chủ Anh Tuấn O9O5.123.456 (có Zalo).",
  );
  const [testResult, setTestResult] = useState<LiveTestResult | null>(null);

  const keepaliveMut = useMutation<{ ok: boolean; refreshed_accounts: number; message: string }, Error>({
    mutationFn: () => api("/admin/llm/keepalive", { method: "POST" }),
    onSuccess: (res) => {
      toast(res.message, res.ok ? "success" : "danger");
      qc.invalidateQueries({ queryKey: ["admin-llm"] });
    },
    onError: (err) => toast(err.message, "danger"),
  });

  const saveQuotaMut = useMutation<unknown, Error>({
    mutationFn: () =>
      api("/admin/llm/quota", {
        method: "PUT",
        body: {
          plan_label: planLabel.trim() || "Muse AI · Gói 2 Tỷ Token",
          total_tokens: Math.max(1000, Number(totalTokens) || 2_000_000_000),
          manual_offset_tokens: Math.max(0, Number(offsetTokens) || 0),
          alert_pct: Math.min(100, Math.max(10, Number(alertPct) || 85)),
        },
      }),
    onSuccess: () => {
      toast("Đã lưu cấu hình hạn mức gói Token LLM", "success");
      setEditingQuota(false);
      qc.invalidateQueries({ queryKey: ["admin-llm"] });
    },
    onError: (err) => toast(err.message, "danger"),
  });

  const testLlmMut = useMutation<LiveTestResult, Error>({
    mutationFn: () => api("/admin/llm/test", { method: "POST", body: { prompt: samplePrompt } }),
    onSuccess: (res) => {
      setTestResult(res);
      toast(
        res.ok ? `Mô hình ${res.model} phản hồi trong ${num(res.latency_ms)} ms` : "LLM không phản hồi, đã chuyển dự phòng ML CPU",
        res.ok ? "success" : "info",
      );
      qc.invalidateQueries({ queryKey: ["admin-llm"] });
    },
    onError: (err) => toast(err.message, "danger"),
  });

  if (!data) {
    return (
      <DashboardLayout role="admin" title="Quản Lý LLM">
        <Spinner />
      </DashboardLayout>
    );
  }

  const { provider, quota, gateway, by_task, daily } = data;
  const isWarning = quota.used_pct >= quota.alert_pct;

  const openQuotaEditor = () => {
    setPlanLabel(quota.plan_label);
    setTotalTokens(String(quota.total_tokens));
    setOffsetTokens(String(quota.manual_offset_tokens));
    setAlertPct(String(quota.alert_pct));
    setEditingQuota((v) => !v);
  };

  return (
    <DashboardLayout
      role="admin"
      title="Quản Lý LLM"
      sub={`${provider.provider_label} · Mô hình đang chạy: ${provider.active_label}`}
      right={
        <>
          <Badge tone={provider.online ? "Success" : "Warning"} dot>
            {provider.online ? `LLM trực tuyến (${provider.model})` : "Dự phòng ML CPU"}
          </Badge>
          {gateway.reachable ? (
            <Button
              variant="secondary"
              icon={<ShieldCheck className="h-4 w-4" />}
              loading={keepaliveMut.isPending}
              onClick={() => keepaliveMut.mutate()}
            >
              Gia hạn phiên ngay
            </Button>
          ) : null}
          <Button
            variant="secondary"
            icon={<RefreshCw className={`h-4 w-4 ${isFetching ? "animate-spin" : ""}`} />}
            onClick={() => refetch()}
          >
            Làm mới
          </Button>
        </>
      }
    >
      {/* 4 thẻ KPI chính */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Token còn lại"
          value={num(quota.remaining_tokens)}
          delta={`Còn ${String(quota.remaining_pct).replace(".", ",")}% của gói ${formatCompactTokens(quota.total_tokens)}`}
          tone={isWarning ? "warning" : "success"}
        />
        <StatCard
          label="Đã sử dụng (tích lũy)"
          value={num(quota.used_tokens)}
          delta={`Hôm nay: ${num(quota.tokens_today)} token · 30 ngày: ${num(quota.tokens_30d)}`}
          tone="muted"
        />
        <StatCard
          label="Ước tính lượt trích xuất còn lại"
          value={`~${formatCompactTokens(quota.estimated_calls_left)}`}
          delta={`Trung bình ~${num(quota.avg_tokens_per_call)} token / lượt gọi`}
          tone="success"
        />
        <StatCard
          label="Hiệu năng Gateway 24h"
          value={gateway.reachable && gateway.stats_24h.avg_latency_ms > 0 ? `${num(gateway.stats_24h.avg_latency_ms)} ms` : `${num(quota.calls_today)} lượt`}
          delta={
            gateway.reachable
              ? `Thành công ${String(gateway.stats_24h.success_rate).replace(".", ",")}% (${num(gateway.stats_24h.ok_calls)}/${num(gateway.stats_24h.total_calls)} lượt)`
              : `${num(quota.system_calls)} lượt gọi toàn hệ thống`
          }
          tone="success"
        />
      </div>

      {/* Thanh hạn mức gói 2 tỷ Token + Cấu hình */}
      <Card className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <IconBox icon={Sparkles} tone="violet" size={44} />
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-bold">{quota.plan_label}</h2>
                <Badge tone="Violet">{provider.model}</Badge>
                {gateway.engine_backend ? <Badge tone="Info">Engine: {gateway.engine_backend}</Badge> : null}
              </div>
              <p className="mt-0.5 text-sm text-ink-3">
                Đã dùng <strong className="text-ink">{num(quota.used_tokens)}</strong> /{" "}
                <strong className="text-ink">{num(quota.total_tokens)}</strong> token (còn lại{" "}
                <strong className="text-success">{num(quota.remaining_tokens)}</strong> token)
              </p>
            </div>
          </div>
          <Button variant="secondary" icon={<Sliders className="h-4 w-4" />} onClick={openQuotaEditor}>
            {editingQuota ? "Đóng chỉnh hạn mức" : "Chỉnh hạn mức gói"}
          </Button>
        </div>

        <div className="space-y-2">
          <Bar value={Math.max(1, quota.remaining_pct)} tone={isWarning ? "warning" : "violet"} height={12} />
          <div className="flex flex-wrap justify-between gap-2 text-xs text-ink-3">
            <span>Ngưỡng cảnh báo: khi tiêu thụ vượt {quota.alert_pct}% tổng gói</span>
            <span>Dự phòng tự động khi hết hạn mức: {provider.fallback_label}</span>
          </div>
        </div>

        {editingQuota ? (
          <div className="grid gap-4 rounded-lg border border-line bg-canvas p-4 sm:grid-cols-2 xl:grid-cols-4">
            <Field
              label="Tên gói LLM"
              value={planLabel}
              onChange={(e) => setPlanLabel(e.target.value)}
              placeholder="Muse AI · Gói 2 Tỷ Token"
            />
            <Field
              label="Tổng hạn mức (Token)"
              type="number"
              min={1000}
              value={totalTokens}
              onChange={(e) => setTotalTokens(e.target.value)}
            />
            <Field
              label="Token đã dùng ngoài hệ thống"
              type="number"
              min={0}
              value={offsetTokens}
              onChange={(e) => setOffsetTokens(e.target.value)}
              helper="Cộng bù nếu tài khoản đã dùng trước trên web"
            />
            <div className="flex flex-col justify-between gap-2">
              <Field
                label="Cảnh báo khi vượt (%)"
                type="number"
                min={10}
                max={100}
                value={alertPct}
                onChange={(e) => setAlertPct(e.target.value)}
              />
              <Button loading={saveQuotaMut.isPending} onClick={() => saveQuotaMut.mutate()} full>
                Lưu hạn mức
              </Button>
            </div>
          </div>
        ) : null}
      </Card>

      {/* Biểu đồ 14 ngày & Trạng thái tài khoản Pool */}
      <div className="grid gap-6 xl:grid-cols-3">
        <Card className="space-y-4 xl:col-span-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <IconBox icon={Activity} tone="primary" size={36} />
              <div>
                <h3 className="text-base font-bold">Lượng Token tiêu thụ 14 ngày gần nhất</h3>
                <p className="text-xs text-ink-3">Ghi nhận tự động từ luồng cào dữ liệu 24/7 và tìm kiếm ngôn ngữ tự nhiên</p>
              </div>
            </div>
            <Badge tone="Neutral">30 ngày: {num(quota.calls_30d)} lượt gọi</Badge>
          </div>
          <div className="h-[240px] w-full">
            <ResponsiveContainer width="100%" height={240} minWidth={0}>
              <BarChart data={daily} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                <XAxis dataKey="label" tick={{ fontSize: 12 }} stroke={col("ink-3")} />
                <YAxis tick={{ fontSize: 12 }} stroke={col("ink-3")} />
                <Tooltip
                  formatter={(val: number) => [`${num(val)} token`, "Tiêu thụ"]}
                  contentStyle={{ borderRadius: 10, border: "1px solid rgba(148,163,184,0.3)" }}
                />
                <RBar dataKey="tokens" fill={col("violet")} radius={[6, 6, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <Card className="space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <IconBox icon={Server} tone="success" size={36} />
              <div>
                <h3 className="text-base font-bold">Tài khoản & Cổng kết nối</h3>
                <p className="text-xs text-ink-3">{provider.base_url || provider.provider_label}</p>
              </div>
            </div>
            <Badge tone={gateway.reachable ? "Success" : "Neutral"}>
              {gateway.reachable ? `${gateway.accounts_online}/${gateway.accounts_total} sẵn sàng` : `${provider.keys_available}/${provider.keys_count} key`}
            </Badge>
          </div>

          {gateway.accounts.length > 0 ? (
            <div className="space-y-3">
              {gateway.accounts.map((acc) => (
                <div key={acc.id} className="space-y-2 rounded-lg border border-line bg-canvas p-3.5 text-sm">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-ink">{acc.label}</span>
                    <Badge tone={acc.ok && acc.assigned ? "Success" : "Warning"} dot>
                      {acc.ok && acc.assigned ? "Đã cấp phát VM" : "Chờ gia hạn"}
                    </Badge>
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-xs text-ink-3">
                    <span>Proxy VN: {acc.has_proxy ? "Đang bật" : "Không"}</span>
                    <span>Lượt gọi: {num(acc.use_count)}</span>
                    <span className="col-span-2 flex items-center gap-1">
                      <Clock className="h-3.5 w-3.5" /> Hạn phiên: {formatDateTime(acc.expires_at)}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="rounded-lg border border-line bg-canvas p-4 text-sm text-ink-2">
              Đang kết nối trực tiếp qua khóa API ({provider.keys_available}/{provider.keys_count} key khả dụng). Khi chạm giới hạn tốc độ, hệ thống tự động xoay vòng key hoặc rơi về {provider.fallback_label}.
            </div>
          )}

          {/* Phân bổ theo tác vụ */}
          <div className="space-y-2.5 pt-2">
            <div className="text-xs font-semibold uppercase tracking-wide text-ink-3">Phân bổ theo tác vụ</div>
            {by_task.length > 0 ? (
              by_task.map((t) => (
                <div key={`${t.task}-${t.model}`} className="space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-ink">{t.label}</span>
                    <span className="text-ink-3">
                      {num(t.tokens)} token ({num(t.calls)} lượt)
                    </span>
                  </div>
                  <Bar value={t.share_pct} tone="primary" height={6} />
                </div>
              ))
            ) : (
              <div className="text-xs text-ink-3">Chưa phát sinh lượt gọi trong kỳ.</div>
            )}
          </div>
        </Card>
      </div>

      {/* Khung Test trực tiếp LLM */}
      <Card className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <IconBox icon={Cpu} tone="violet" size={36} />
            <div>
              <h3 className="text-base font-bold">Kiểm thử trích xuất LLM trực tiếp</h3>
              <p className="text-xs text-ink-3">Gửi thử một đoạn tin đăng bất kỳ lên {provider.model} để kiểm tra kết nối và tốc độ bóc tách JSON</p>
            </div>
          </div>
          <Button
            icon={<Play className="h-4 w-4" />}
            loading={testLlmMut.isPending}
            onClick={() => testLlmMut.mutate()}
          >
            Chạy thử LLM
          </Button>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <TextArea
            label="Nội dung tin phòng trọ thử nghiệm"
            value={samplePrompt}
            onChange={(e) => setSamplePrompt(e.target.value)}
          />
          <div className="flex flex-col justify-between rounded-lg border border-line bg-canvas p-4 text-sm">
            {testResult ? (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Badge tone={testResult.ok ? "Success" : "Warning"}>
                    {testResult.ok ? `Thành công · ${testResult.model}` : "Đang dùng dự phòng ML CPU"}
                  </Badge>
                  <span className="flex items-center gap-1 text-xs font-semibold text-ink-2">
                    <Gauge className="h-3.5 w-3.5" /> {num(testResult.latency_ms)} ms
                  </span>
                </div>
                <pre className="max-h-[140px] overflow-auto rounded-md bg-surface p-3 text-xs text-ink">
                  {JSON.stringify(testResult.result, null, 2)}
                </pre>
              </div>
            ) : (
              <div className="flex h-full items-center justify-center py-6 text-center text-xs text-ink-3">
                Bấm “Chạy thử LLM” để xem kết quả JSON thực tế và độ trễ phản hồi từ mô hình {provider.model}.
              </div>
            )}
          </div>
        </div>
      </Card>

      {/* Nhật ký gọi LLM thời gian thực */}
      {gateway.recent_calls.length > 0 ? (
        <Card className="space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <IconBox icon={CheckCircle2} tone="success" size={36} />
              <div>
                <h3 className="text-base font-bold">Nhật ký các lượt gọi LLM gần nhất</h3>
                <p className="text-xs text-ink-3">15 truy vấn trực tiếp gần nhất đi qua cổng {provider.model}</p>
              </div>
            </div>
          </div>
          <Table head={["Thời gian", "Mô hình", "Trạng thái", "Độ trễ", "Nội dung tóm tắt"]} widths={["170px", "130px", "120px", "110px"]}>
            {gateway.recent_calls.map((c, idx) => (
              <tr key={`${c.created_at}-${idx}`} className="hover:bg-muted/40">
                <td className="px-4 py-3 text-xs text-ink-2">{c.created_at}</td>
                <td className="px-4 py-3 font-medium">{c.model}</td>
                <td className="px-4 py-3">
                  <Badge tone={c.status >= 200 && c.status < 400 ? "Success" : "Danger"}>
                    HTTP {c.status}
                  </Badge>
                </td>
                <td className="px-4 py-3 text-xs font-medium">{num(c.latency_ms)} ms</td>
                <td className="px-4 py-3 text-xs text-ink-2">{c.error ? `Lỗi: ${c.error}` : c.prompt_preview}</td>
              </tr>
            ))}
          </Table>
        </Card>
      ) : null}
    </DashboardLayout>
  );
}
