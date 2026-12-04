import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/ui";
import { AuthProvider } from "../lib/auth";
import { api } from "../lib/api";
import Search from "./Search";

vi.mock("../lib/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../lib/api")>();
  return { ...original, api: vi.fn() };
});

vi.mock("../components/MapView", () => ({
  MapView: () => <div data-testid="mock-map" />,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function wrap(ui: ReactNode) {
  return (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/tim-kiem"]}>
        <AuthProvider>
          <ToastProvider>{ui}</ToastProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("Search quick contact filters", () => {
  it("toggles Có SĐT and Có Zalo quick filter pills and passes has_phone / has_zalo to /search", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/catalog") {
        return { amenities: [], districts: ["Liên Chiểu"], schools: [], room_types: [], report_reasons: [] };
      }
      if (path === "/search") {
        return {
          engine: "elasticsearch",
          total: 12,
          page: 1,
          pages: 1,
          hidden_risky: 0,
          merged_duplicates: 0,
          source_count: 2,
          items: [],
          pins: [],
          school: null,
          filters: { districts: [], amenities: [], room_types: [], hide_high_risk: true, has_phone: false, has_zalo: false, sort: "match" },
          chips: [],
          parse_engine: "rule",
        };
      }
      return {};
    });

    render(wrap(<Search />));

    const phoneBtn = await screen.findByRole("button", { name: /^Có SĐT$/i });
    const zaloBtn = screen.getByRole("button", { name: /^Có Zalo$/i });

    fireEvent.click(phoneBtn);
    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        "/search",
        expect.objectContaining({
          body: expect.objectContaining({
            filters: expect.objectContaining({ has_phone: true }),
          }),
        }),
      );
    });

    fireEvent.click(zaloBtn);
    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        "/search",
        expect.objectContaining({
          body: expect.objectContaining({
            filters: expect.objectContaining({ has_zalo: true }),
          }),
        }),
      );
    });
  });
});
