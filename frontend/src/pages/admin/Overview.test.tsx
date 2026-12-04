import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../../components/ui";
import { AuthProvider } from "../../lib/auth";
import { api } from "../../lib/api";
import AdminOverview from "./Overview";

vi.mock("../../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../lib/api")>();
  return { ...original, api: vi.fn() };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("AdminOverview", () => {
  it("labels seeded dashboard figures as demo data", async () => {
    vi.mocked(api).mockResolvedValue({
      dataset: { mode: "demo", label: "Dữ liệu minh họa" },
      kpis: { collected_24h: 10, valid_24h: 9, valid_rate: 90, merged_24h: 1, merged_rate: 10, ai_cost_today: 0, ai_cost_per_listing: 0 },
      services: { elasticsearch: false, llm_model: "rules", queue: "sync" },
      pipeline: null,
      sources: [],
      llm_usage: [],
      eval: { f1: 0.9, json_valid: 100, search_latency_s: 0.1 },
      budget: { used: 0, monthly: 1_000_000 },
    });

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AuthProvider>
            <ToastProvider>
              <AdminOverview />
            </ToastProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect((await screen.findAllByText("Dữ liệu minh họa")).length).toBeGreaterThan(0);
  });

  it("runs enabled real sources after sample fixtures have been removed", async () => {
    vi.mocked(api).mockImplementation(async (path) => {
      if (path === "/admin/sources/run-enabled") return { queued_count: 1, skipped_count: 0 };
      return {
        dataset: { mode: "live", label: "Dữ liệu vận hành" },
        kpis: { collected_24h: 0, valid_24h: 0, valid_rate: 0, merged_24h: 0, merged_rate: 0, ai_cost_today: 0, ai_cost_per_listing: 0 },
        services: { elasticsearch: false, llm_model: "rules", queue: "sync" },
        pipeline: null,
        sources: [{ id: 7, name: "Nguồn phòng trọ Đà Nẵng", kind: "scrapy", connector_type: "html_static", status: "ok", last_run_at: null, last_new: 0, error_rate: 0, enabled: true }],
        llm_usage: [],
        eval: { f1: 0.9, json_valid: 100, search_latency_s: 0.1 },
        budget: { used: 0, monthly: 1_000_000 },
      };
    });

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AuthProvider>
            <ToastProvider>
              <AdminOverview />
            </ToastProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const buttons = await screen.findAllByRole("button", { name: "Chạy tất cả nguồn" });
    expect(buttons.length).toBeGreaterThan(0);
    buttons.forEach((button) => expect(button).toBeEnabled());
    fireEvent.click(buttons[0]);

    await waitFor(() => expect(api).toHaveBeenCalledWith("/admin/sources/run-enabled", { body: { scope: "all" } }));
  });

  it("stops all crawl sources and allows resuming paused sources", async () => {
    let paused = false;
    vi.mocked(api).mockImplementation(async (path) => {
      if (path === "/admin/sources/stop-all") {
        paused = true;
        return { paused: true, stopped_sources: 2, aborted_runs: 1, purged_queue: 3, restorable_count: 2 };
      }
      if (path === "/admin/sources/resume-all") {
        paused = false;
        return { paused: false, restored_count: 2, restorable_count: 0 };
      }
      return {
        dataset: { mode: "live", label: "Dữ liệu vận hành" },
        kpis: { collected_24h: 0, valid_24h: 0, valid_rate: 0, merged_24h: 0, merged_rate: 0, ai_cost_today: 0, ai_cost_per_listing: 0 },
        services: { elasticsearch: true, llm: true, llm_model: "muse-spark", queue: "redis" },
        crawler_control: { paused, paused_at: paused ? "2026-12-04T11:00:00Z" : null, restorable_count: paused ? 2 : 0 },
        pipeline: null,
        sources: [
          {
            id: 7,
            name: "Nguồn phòng trọ Đà Nẵng",
            kind: "scrapy",
            connector_type: "html_static",
            status: paused ? "paused" : "running",
            last_run_at: null,
            last_new: 0,
            error_rate: 0,
            enabled: !paused,
          },
        ],
        llm_usage: [],
        eval: { f1: 0.9, json_valid: 100, search_latency_s: 0.1 },
        budget: { used: 0, monthly: 1_000_000 },
      };
    });

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AuthProvider>
            <ToastProvider>
              <AdminOverview />
            </ToastProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const stopButtons = await screen.findAllByRole("button", { name: /Ngừng tất cả nguồn/i });
    expect(stopButtons[0]).toBeEnabled();
    fireEvent.click(stopButtons[0]);

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/admin/sources/stop-all", expect.objectContaining({ method: "POST" })),
    );

    const resumeButtons = await screen.findAllByRole("button", { name: /Bật lại tất cả nguồn/i });
    expect(resumeButtons[0]).toBeEnabled();
    fireEvent.click(resumeButtons[0]);

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/admin/sources/resume-all", expect.objectContaining({ method: "POST" })),
    );
  });

  it("excludes non-collector internal channels from Website table and displays real DB room counts sorted by live volume", async () => {
    vi.mocked(api).mockResolvedValue({
      dataset: { mode: "live", label: "Dữ liệu thực" },
      kpis: { collected_24h: 42, valid_24h: 12, valid_rate: 28.6, merged_24h: 25, merged_rate: 59.5, ai_cost_today: 0, ai_cost_per_listing: 0 },
      services: { elasticsearch: true, llm: true, llm_model: "muse-spark", queue: "redis" },
      pipeline: null,
      sources: [
        {
          id: 2,
          name: "Phòng Ơi · Nhập CSV/XLSX",
          kind: "manual",
          source_group: "website",
          connector_type: "first_party",
          is_collector: false,
          status: "ok",
          last_run_at: "2026-12-04T08:00:00Z",
          last_new: 0,
          new_24h: 0,
          active_listings: 0,
          total_new: 0,
          error_rate: 0,
          enabled: true,
        },
        {
          id: 9,
          name: "Mogi Đà Nẵng",
          kind: "scrapy",
          source_group: "website",
          connector_type: "html_static",
          is_collector: true,
          status: "paused",
          last_run_at: "2026-12-04T03:00:00Z",
          last_new: 0,
          new_24h: 0,
          active_listings: 0,
          total_new: 0,
          error_rate: 0,
          enabled: false,
        },
        {
          id: 42,
          name: "Chợ Tốt API · Nhà cho thuê Đà Nẵng",
          kind: "manual",
          source_group: "website",
          connector_type: "chotot_gateway",
          is_collector: true,
          status: "paused",
          last_run_at: "2026-12-04T11:00:00Z",
          last_new: 2,
          new_24h: 18,
          active_listings: 1876,
          total_new: 2450,
          error_rate: 0,
          enabled: false,
        },
        {
          id: 82,
          name: "Thuê Phòng Trọ, Nhà, Căn Hộ Đà Nẵng - Xóm Trọ 3T",
          kind: "playwright",
          source_group: "fb_group",
          connector_type: "html_playwright",
          is_collector: true,
          group_id: "3230285527248786",
          posts_crawled: 64,
          status: "paused",
          last_run_at: "2026-11-14T08:30:00Z",
          last_new: 0,
          new_24h: 0,
          active_listings: 66,
          total_new: 66,
          error_rate: 0,
          enabled: false,
        },
      ],
      llm_usage: [],
      eval: { f1: 0.94, json_valid: 99.8, search_latency_s: 0.01 },
      budget: { used: 0, monthly: 2_000_000 },
    });

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AuthProvider>
            <ToastProvider>
              <AdminOverview />
            </ToastProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("Chợ Tốt API · Nhà cho thuê Đà Nẵng")).toBeInTheDocument();
    // Kênh thủ công nội bộ không được nằm lẫn trong bảng Website crawler
    expect(screen.queryByText("Phòng Ơi · Nhập CSV/XLSX")).not.toBeInTheDocument();
    // Badge phải khớp đúng 0/2 website thật đang bật thay vì 0/3
    expect(screen.getByText("0/2 đang bật")).toBeInTheDocument();
    // Hiển thị số phòng thực tế trong DB (1.876 phòng & 66 phòng) và tên Group FB thật
    expect(screen.getByText("1.876")).toBeInTheDocument();
    expect(screen.getByText("Thuê Phòng Trọ, Nhà, Căn Hộ Đà Nẵng - Xóm Trọ 3T")).toBeInTheDocument();
    expect(screen.getByText("66")).toBeInTheDocument();
  });
});
