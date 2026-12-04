import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../../components/ui";
import { AuthProvider } from "../../lib/auth";
import { api } from "../../lib/api";
import AdminLlmManager from "./LlmManager";

vi.mock("../../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../lib/api")>();
  return { ...original, api: vi.fn() };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function wrap(ui: ReactNode, path = "/admin/llm") {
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

const sampleLlmOverview = {
  provider: {
    online: true,
    provider_key: "openai",
    provider_label: "Muse AI Gateway (Noise WebSocket)",
    model: "muse-spark",
    active_label: "muse-spark + ML CPU (LinearSVC + RF)",
    base_url: "http://127.0.0.1:8090/v1",
    fallback_label: "ML CPU (LinearSVC + RandomForest) · Bộ phân tích Đà Nẵng",
    keys_count: 1,
    keys_available: 1,
  },
  quota: {
    total_tokens: 2_000_000_000,
    used_tokens: 50_000,
    system_tokens: 50_000,
    system_calls: 120,
    manual_offset_tokens: 0,
    remaining_tokens: 1_999_950_000,
    used_pct: 0.0025,
    remaining_pct: 99.9975,
    alert_pct: 85,
    tokens_today: 18_400,
    calls_today: 45,
    tokens_30d: 50_000,
    calls_30d: 120,
    avg_tokens_per_call: 417,
    estimated_calls_left: 4_796_043,
    plan_label: "Muse AI · Gói 2 Tỷ Token",
  },
  gateway: {
    reachable: true,
    engine_backend: "protocol",
    accounts_total: 1,
    accounts_online: 1,
    accounts: [
      {
        id: "5ed6e98589b2",
        label: "leo***@nyxuex.site",
        ok: true,
        assigned: true,
        enabled: true,
        has_proxy: true,
        use_count: 85,
        expires_at: "2026-12-06T10:47:26+00:00",
      },
    ],
    stats_24h: {
      total_calls: 85,
      ok_calls: 79,
      fail_calls: 6,
      success_rate: 92.9,
      avg_latency_ms: 4318,
    },
    recent_calls: [
      {
        created_at: "2026-12-04 10:52:51",
        model: "muse-spark",
        status: 200,
        latency_ms: 4823,
        prompt_preview: "Cho thuê căn hộ chung cư Hòa Hiệp Nam, quận Liên Chiểu",
        error: null,
      },
    ],
  },
  by_task: [
    { task: "extract", label: "Trích xuất thông tin tin đăng", model: "muse-spark", calls: 100, tokens: 42_000, share_pct: 84.0 },
    { task: "query", label: "Phân tích câu tìm kiếm tự nhiên", model: "muse-spark", calls: 20, tokens: 8_000, share_pct: 16.0 },
  ],
  daily: Array.from({ length: 14 }, (_, idx) => ({
    date: `2026-11-${21 + idx}`,
    label: `${21 + idx}/11`,
    tokens: 3500,
    calls: 8,
    extract: 2800,
    query: 700,
    other: 0,
  })),
};

describe("AdminLlmManager", () => {
  it("renders sidebar link Quản Lý LLM, remaining tokens out of 2B, pool account, and runs live test", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/admin/llm") return sampleLlmOverview;
      if (path === "/admin/llm/test") {
        return {
          ok: true,
          model: "muse-spark",
          latency_ms: 3210,
          result: { district: "Liên Chiểu", price: 2500000, room_type: "phong_tro", amenities: ["gac_lung"] },
          fallback_used: false,
        };
      }
      return {};
    });

    render(wrap(<AdminLlmManager />));

    expect((await screen.findAllByText("1.999.950.000")).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("link", { name: /Quản Lý LLM/i })).toHaveAttribute("href", "/admin/llm");
    expect(screen.getAllByText(/Muse AI · Gói 2 Tỷ Token/i).length).toBeGreaterThan(0);
    expect(screen.getByText("leo***@nyxuex.site")).toBeInTheDocument();
    expect(screen.getByText(/Cho thuê căn hộ chung cư Hòa Hiệp Nam/)).toBeInTheDocument();

    const testBtn = screen.getByRole("button", { name: /Chạy thử LLM/i });
    fireEvent.click(testBtn);

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith("/admin/llm/test", expect.objectContaining({ method: "POST" }));
    });
    expect((await screen.findAllByText(/3\.210 ms/)).length).toBeGreaterThanOrEqual(1);
  });
});
