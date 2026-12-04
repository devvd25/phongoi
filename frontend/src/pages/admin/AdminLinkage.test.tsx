import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../../components/ui";
import { AuthProvider } from "../../lib/auth";
import { api } from "../../lib/api";
import AdminModeration from "./Moderation";
import AdminOverview from "./Overview";
import AdminPipeline from "./Pipeline";
import AdminReports from "./Reports";

vi.mock("../../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../lib/api")>();
  return { ...original, api: vi.fn() };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function wrap(ui: ReactNode, path = "/admin") {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <AuthProvider>
          <ToastProvider>{ui}</ToastProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

const window24h = {
  runs: 158, collected: 20657, new: 393, dup: 17006, filtered: 3258, errors: 0, hours: 24,
  since: "2026-12-03T07:00:00Z", until: "2026-12-04T07:00:00Z", last_run_at: "2026-12-04T06:58:00Z",
  by_group: {
    website: { runs: 158, collected: 20657, new: 393, dup: 17006, filtered: 3258, errors: 0 },
    fb_group: { runs: 0, collected: 0, new: 0, dup: 0, filtered: 0, errors: 0 },
  },
};
const funnel = {
  scope: "24h", window_hours: 24, started_at: window24h.since, ended_at: window24h.until, last_run_at: window24h.last_run_at, runs: 158, status: "success",
  stages: [
    { key: "collect", label: "Thu thập", tool: "Scrapy / Playwright / API", count: 20657 },
    { key: "clean", label: "Làm sạch, lọc", tool: "Bộ lọc luật + ML CPU", count: 17399, removed: 3258 },
    { key: "extract", label: "Trích xuất thông tin", tool: "Bộ luật + ML CPU", count: 17399 },
    { key: "dedupe", label: "Gộp tin trùng", tool: "Ảnh + văn bản", count: 393, merged: 17006 },
    { key: "risk", label: "Chấm rủi ro", tool: "Mô hình phân loại", count: 393 },
    { key: "index", label: "Đánh chỉ mục", tool: "Chỉ mục SQL", count: 393 },
  ],
};
const services = { elasticsearch: false, llm: false, llm_model: "ML CPU", queue: "redis" };

describe("Admin pages share one set of linked figures", () => {
  it("overview KPIs add up to collected, show real service state and link to detail pages", async () => {
    vi.mocked(api).mockResolvedValue({
      dataset: { mode: "live", label: "Dữ liệu vận hành" },
      kpis: { collected_24h: 20657, valid_24h: 393, valid_rate: 1.9, merged_24h: 17006, merged_rate: 82.3, filtered_24h: 3258, filtered_rate: 15.8, errors_24h: 0, ai_cost_today: 0, ai_cost_per_listing: 0 },
      services,
      window: window24h,
      pipeline: funnel,
      moderation: { queue: 1077, ai_flagged: 1077, reported_listings: 0, pending: 0, reports_new: 0, high_risk: 165 },
      sources: [],
      llm_usage: [],
      eval: { f1: 0.9, json_valid: 100, search_latency_s: 0.1 },
      budget: { used: 0, monthly: 2_000_000 },
    });

    render(wrap(<AdminOverview />));

    expect(await screen.findByText("3.258")).toBeInTheDocument();
    expect(screen.queryByText("Tất cả dịch vụ hoạt động")).not.toBeInTheDocument();
    expect(screen.getAllByText(/Elasticsearch, LLM đang tắt/).length).toBeGreaterThan(0);
    expect(screen.getByText(/24 giờ qua/)).toBeInTheDocument();
    expect(screen.getByText(/đã gộp 17\.006/)).toBeInTheDocument();

    const collectedCard = screen.getByRole("link", { name: /Tin thu thập 24 giờ/ });
    expect(collectedCard).toHaveAttribute("href", "/admin/pipeline");
    expect(screen.getByRole("link", { name: /AI cảnh báo rủi ro/ })).toHaveAttribute("href", "/admin/kiem-duyet?tab=ai");
    expect(screen.getByRole("link", { name: /Báo cáo mới/ })).toHaveAttribute("href", "/admin/bao-cao?status=new");
    expect(screen.getByRole("link", { name: /Tin chờ duyệt/ })).toHaveAttribute("href", "/admin/kiem-duyet?tab=pending");
    expect(document.querySelector('a[href="/admin/chi-phi-ai"]')).toBeNull();
  });

  it("pipeline page shows the same 24h funnel and links each run back to its source", async () => {
    vi.mocked(api).mockResolvedValue({
      services,
      window: window24h,
      kpis: { collected_24h: 20657, valid_24h: 393, valid_rate: 1.9, merged_24h: 17006, merged_rate: 82.3, filtered_24h: 3258, filtered_rate: 15.8, errors_24h: 0 },
      funnel,
      recent_runs: [{ id: 4021, source_id: 7, source_name: "Mua Bán Đà Nẵng", source_group: "website", started_at: "2026-12-04T06:50:00Z", duration_s: 65, status: "success", collected: 120, new: 4, dup: 100, filtered: 16, errors: 0, message: "" }],
      latest: null,
      runs: [],
      field_accuracy: [],
      prompt_versions: [],
      issues: [],
    });

    render(wrap(<AdminPipeline />, "/admin/pipeline"));

    expect(await screen.findByText(/24 giờ qua/)).toBeInTheDocument();
    expect(screen.getAllByText("20.657").length).toBeGreaterThan(0);
    const sourceLink = screen.getByRole("link", { name: "Mua Bán Đà Nẵng" });
    expect(sourceLink).toHaveAttribute("href", "/admin/nguon?tab=website&source=7");
    const row = sourceLink.closest("tr") as HTMLElement;
    expect(within(row).getByText("100")).toBeInTheDocument();
  });

  it("report rows open the exact listing in moderation", async () => {
    vi.mocked(api).mockResolvedValue({
      kpis: { total: 1, new: 1, processing: 0, confirmed: 0, confirmed_rate: 0, avg_hours: 0 },
      by_reason: [{ reason: "Đòi cọc trước", share: 1 }],
      items: [{ id: 5, code: "#R005", listing_id: 42, listing_title: "Phòng trọ Hòa Khánh", reason: "Đòi cọc trước", reporter: "SV Bách khoa", status: "new", created_at: "2026-12-04T06:00:00Z" }],
    });

    render(wrap(<AdminReports />, "/admin/bao-cao?status=new"));

    expect(await screen.findByRole("link", { name: "Phòng trọ Hòa Khánh" })).toHaveAttribute("href", "/admin/kiem-duyet?tab=reports&listing=42");
    expect(api).toHaveBeenCalledWith("/admin/reports?status=new");
  });

  it("moderation reads tab and listing from the URL", async () => {
    vi.mocked(api).mockImplementation(async (path) => {
      if (String(path).startsWith("/admin/moderation?")) return { counts: { queue: 1, ai: 0, reports: 1, pending: 0 }, items: [] };
      return { id: 42, title: "Phòng trọ Hòa Khánh", image: null, status: "active", sources: [], risk: { score: 70, reasons: [] }, reports: [] };
    });

    render(wrap(<AdminModeration />, "/admin/kiem-duyet?tab=reports&listing=42"));

    expect(await screen.findByRole("heading", { name: "Phòng trọ Hòa Khánh" })).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith("/admin/moderation?tab=reports");
    expect(api).toHaveBeenCalledWith("/admin/moderation/42");
  });
});
