import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../../components/ui";
import { AuthProvider } from "../../lib/auth";
import { api } from "../../lib/api";
import LiveSystem from "./LiveSystem";

vi.mock("../../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../../lib/api")>();
  return { ...original, api: vi.fn() };
});

class MockResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.defineProperty(globalThis, "ResizeObserver", {
  writable: true,
  configurable: true,
  value: MockResizeObserver,
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function wrap(ui: ReactNode) {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/admin/live-system"]}>
        <AuthProvider>
          <ToastProvider>{ui}</ToastProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("LiveSystem n8n visualizer", () => {
  it("renders visual architecture nodes, real crawled post preview card, and Muse-Spark visual inspector", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (String(path).startsWith("/admin/live-system/state")) {
        return {
          services: { elasticsearch: true, llm: true, llm_model: "muse-spark + ML CPU", queue: "redis" },
          stats_24h: { collected: 17072, valid: 300, merged: 13972, filtered: 2800, active_listings: 8113, moderation_queue: 12 },
          crawlable_sources: [
            { id: 42, name: "Chợ Tốt API · Nhà cho thuê Đà Nẵng", source_group: "website", active_listings: 1593 },
          ],
          nodes: [
            { id: "crawler", title: "1. Quét Bài Thực Tế", subtitle: "Scrapy · REST API · FB Bot", category: "collect" },
            { id: "preprocess", title: "2. Tiền Lọc & Làm Sạch", subtitle: "SSRF · Tuổi tin <=30d", category: "filter" },
            { id: "ml_gate", title: "3. Phân Loại ML CPU", subtitle: "Calibrated LinearSVC", category: "ml" },
            { id: "muse_llm", title: "4. Muse-Spark LLM", subtitle: "Noise WS · Bóc tách thực thể", category: "llm" },
            { id: "rule_verify", title: "5. Hậu Kiểm Rule-Base", subtitle: "Chống ảo giác · SĐT & Zalo", category: "rule" },
            { id: "dedupe", title: "6. Khử Trùng Đa Tầng", subtitle: "URL · SHA-256 · MD5 Ảnh", category: "rule" },
            { id: "pricing_ai", title: "7. Định Giá ML + XAI", subtitle: "70% GBR + 30% Phân khúc", category: "ml" },
            { id: "risk_engine", title: "8. Chấm Rủi Ro & Chất Lượng", subtitle: "9 Luật Scam 0-100", category: "rule" },
            { id: "moderation_gate", title: "9. Cổng Kiểm Duyệt", subtitle: "Phân luồng Tự động / Admin", category: "gate" },
            { id: "published_web", title: "10. Hiển Thị Lên Website", subtitle: "TiDB · Elasticsearch · UI", category: "output" },
          ],
          edges: [
            { id: "e1", source: "crawler", target: "preprocess", label: "Bài thô" },
            { id: "e2", source: "preprocess", target: "ml_gate", label: "Đạt chuẩn" },
            { id: "e3", source: "ml_gate", target: "muse_llm", label: "Tin cho thuê" },
            { id: "e4", source: "muse_llm", target: "rule_verify", label: "JSON đề xuất" },
            { id: "e5", source: "rule_verify", target: "dedupe", label: "Đã xác thực" },
            { id: "e6", source: "dedupe", target: "pricing_ai", label: "Phòng mới" },
            { id: "e7", source: "pricing_ai", target: "risk_engine", label: "Định giá XAI" },
            { id: "e8", source: "risk_engine", target: "moderation_gate", label: "Điểm rủi ro" },
            { id: "e9", source: "moderation_gate", target: "published_web", label: "An toàn" },
          ],
          recent_traces: [
            {
              trace_id: "tr_1001",
              started_at: "2026-12-04T15:30:00Z",
              total_ms: 3420,
              final_outcome: "published",
              listing_id: 8801,
              preview: {
                source_name: "Chợ Tốt API · Nhà cho thuê Đà Nẵng",
                url: "https://www.nhatot.com/12345.htm",
                title_hint: "Phòng gác lửng Hòa Khánh Bắc gần ĐH Bách Khoa",
                raw_text: "Cho thuê ptr mới xây Hòa Khánh Bắc, Liên Chiểu 2tr6/tháng, 24m2, có máy lạnh. LH Hoàng Nam 0905123456 (Zalo).",
                images: ["/rooms/room-1.jpg"],
              },
              extracted_visual: {
                title: "Phòng trọ mới xây Hòa Khánh Bắc Liên Chiểu",
                price: 2600000,
                area: 24,
                district: "Liên Chiểu",
                room_type: "phong_tro",
                amenities: ["gac_lung", "may_lanh"],
                contact_phone: "0905123456",
                contact_name: "Hoàng Nam",
                has_zalo: true,
                zalo_status: "confirmed",
                engine: "llm",
                ai_mid_price: 2700000,
                risk_score: 10,
                risk_level: "low",
                quality_score: 8.4,
              },
              steps: [
                { node_id: "crawler", status: "passed", latency_ms: 120, summary: "Lấy bài từ Chợ Tốt API · 1 ảnh thật", detail: {} },
                { node_id: "muse_llm", status: "passed", latency_ms: 3180, summary: "muse-spark bóc tách 2,6 triệu · SĐT 0905 123 456", detail: { model: "muse-spark" } },
                { node_id: "published_web", status: "passed", latency_ms: 18, summary: "Đã lên Website #8801", detail: {} },
              ],
            },
          ],
        };
      }
      return {};
    });

    render(wrap(<LiveSystem />));

    expect((await screen.findAllByText(/4\. Muse-Spark LLM/i)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Chợ Tốt API · Nhà cho thuê Đà Nẵng/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Hoàng Nam/i).length).toBeGreaterThan(0);

    const fullBtn = screen.getByRole("button", { name: /Toàn màn hình/i });
    fireEvent.click(fullBtn);
    expect(screen.getByRole("button", { name: /Thu nhỏ/i })).toBeTruthy();
  });

  it("streams real-time SSE steps visually when clicking Quét Bài Mới & Gọi Muse", async () => {
    vi.mocked(api).mockResolvedValue({
      services: { elasticsearch: true, llm: true, llm_model: "muse-spark + ML CPU", active_label: "muse-spark + ML CPU", queue: "redis" },
      stats_24h: { collected: 100, valid: 20, merged: 70, filtered: 10, active_listings: 8113, moderation_queue: 5 },
      crawlable_sources: [{ id: 42, name: "HelpRent Da Nang API", source_group: "website", active_listings: 412 }],
      nodes: [
        { id: "crawler", title: "1. Quét Bài Thực Tế", subtitle: "Scrapy · REST API", category: "collect" },
        { id: "muse_llm", title: "4. Muse-Spark LLM", subtitle: "Noise WS", category: "llm" },
        { id: "published_web", title: "10. Hiển Thị Lên Website", subtitle: "TiDB · ES", category: "output" },
      ],
      edges: [{ id: "e_crawl_pre", source: "crawler", target: "muse_llm", label: "Bài thô" }],
      recent_traces: [],
    });

    const ssePayload = [
      'data: {"type":"trace_start","trace_id":"tr_live_99"}\n\n',
      'data: {"type":"node_step","step":{"node_id":"crawler","status":"passed","latency_ms":95,"summary":"Đã lấy bài từ HelpRent Da Nang API · 2 ảnh thật","highlights":["HelpRent Da Nang API","2 ảnh hợp lệ"]},"preview":{"source_name":"HelpRent Da Nang API","url":"https://helprent.vn/p/99","title_hint":"Studio Nguyễn Văn Thoại gần biển Mỹ Khê","raw_text":"Cho thuê Studio Nguyễn Văn Thoại Sơn Trà 4tr2/tháng, 30m2. LH Chị Mai 0935888999 có Zalo.","images":["/rooms/room-2.jpg"]}}\n\n',
      'data: {"type":"node_step","step":{"node_id":"muse_llm","status":"passed","latency_ms":2890,"summary":"muse-spark phản hồi sau 2890 ms","highlights":["Mô hình: muse-spark","SĐT đề xuất: 0935888999"]},"partial_extracted":{"title":"Studio Nguyễn Văn Thoại Sơn Trà","price":4200000,"area":30,"district":"Sơn Trà","contact_phone":"0935888999","phone_formatted":"0935 888 999","contact_name":"Chị Mai","has_zalo":true,"zalo_status":"confirmed","engine":"llm"}}\n\n',
      'data: {"type":"trace_complete","trace":{"trace_id":"tr_live_99","started_at":"2026-12-04T16:00:00Z","total_ms":3010,"final_outcome":"published","listing_id":9012,"preview":{"source_name":"HelpRent Da Nang API","url":"https://helprent.vn/p/99","title_hint":"Studio Nguyễn Văn Thoại gần biển Mỹ Khê","raw_text":"Cho thuê Studio Nguyễn Văn Thoại Sơn Trà 4tr2/tháng, 30m2. LH Chị Mai 0935888999 có Zalo.","images":["/rooms/room-2.jpg"]},"extracted_visual":{"title":"Studio Nguyễn Văn Thoại Sơn Trà","price":4200000,"area":30,"district":"Sơn Trà","contact_phone":"0935888999","phone_formatted":"0935 888 999","contact_name":"Chị Mai","has_zalo":true,"zalo_status":"confirmed","engine":"llm","ai_mid_price":4300000,"risk_score":5,"risk_level":"low","quality_score":9.1},"steps":[]}}\n\n',
    ].join("");

    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(ssePayload));
        controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    );

    render(wrap(<LiveSystem />));
    const paceBtn = await screen.findByRole("button", { name: /Nhịp: Thuyết trình/i });
    fireEvent.click(paceBtn);

    const crawlBtn = screen.getByRole("button", { name: /Quét Bài Mới & Gọi Muse/i });
    fireEvent.click(crawlBtn);

    expect((await screen.findAllByText(/Studio Nguyễn Văn Thoại gần biển Mỹ Khê/i)).length).toBeGreaterThan(0);
    expect((await screen.findAllByText(/0935 888 999/i)).length).toBeGreaterThan(0);
    expect((await screen.findAllByText(/Đang soi bước:/i)).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: /Phát lại từng bước/i })).toBeTruthy();
    expect(screen.getAllByText(/Đầu vào/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Đầu ra/i).length).toBeGreaterThan(0);
  });
});
