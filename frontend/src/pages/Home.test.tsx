import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/ui";
import { AuthProvider } from "../lib/auth";
import { api } from "../lib/api";
import Home from "./Home";

vi.mock("../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../lib/api")>();
  return { ...original, api: vi.fn() };
});

class MockIntersectionObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.defineProperty(globalThis, "IntersectionObserver", {
  writable: true,
  configurable: true,
  value: MockIntersectionObserver,
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function wrap(ui: ReactNode) {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/"]}>
        <AuthProvider>
          <ToastProvider>{ui}</ToastProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("Home featured listings & newest priority", () => {
  it("renders all 12 featured rooms and links Xem tất cả directly to /tim-kiem", async () => {
    const mockRooms = Array.from({ length: 12 }, (_, idx) => ({
      id: idx + 1,
      title: `Phòng mới số ${idx + 1}`,
      price: 2_500_000,
      price_tag: "Giá tốt" as const,
      area: 22,
      district: "Liên Chiểu",
      short_address: "Liên Chiểu",
      room_type: "phong_tro",
      room_type_label: "Phòng trọ",
      meta: "22 m² · Phòng trọ · 0,5 km",
      image: "/rooms/room-1.jpg",
      images_count: 3,
      source_count: 2,
      quality_score: 8.2,
      risk_score: 10,
      risk_level: "low" as const,
      posted_at: new Date(Date.now() - idx * 3600_000).toISOString(),
      age: `${idx + 1} giờ trước`,
      match: 95,
      match_breakdown: { budget: 100, distance: 100, amenities: 85, safety: 90 },
      reasons: ["Cách Bách khoa ĐN 0,5 km"],
      distance_km: 0.5,
      has_phone: true,
      has_zalo: true,
      zalo_status: "confirmed" as const,
      phone_masked: "0905 123 ***",
    }));

    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/home") {
        return {
          featured: mockRooms,
          districts: [{ district: "Liên Chiểu", median: 2_300_000, change_30d: -2 }],
          active_listings: 8104,
          sources: 6,
          personalized: true,
          school: "Bách khoa ĐN",
          new_this_week: 420,
          city_median: 2_500_000,
          hidden_risky: 12,
        };
      }
      return {};
    });

    render(wrap(<Home />));

    const lastRoom = await screen.findByText("Phòng mới số 12");
    expect(lastRoom).toBeTruthy();

    const viewAllLink = screen.getByRole("link", { name: /Xem tất cả 8\.104 phòng/i });
    expect(viewAllLink.getAttribute("href")).toBe("/tim-kiem");
  });
});
